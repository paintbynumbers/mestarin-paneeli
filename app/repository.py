"""Database operations: versioned nodes and trees, and the versioned hierarchy.

Time model (see also app/db.py):

* A node or tree is an entity (`*_key` table) with a time series of versions. Each
  version holds the attribute values for a half-open period [from, until). Versions
  are contiguous and never overlap; the first version's start and the last version's
  end form the entity's lifespan.
* A *change effective from date D* splits the version that contains D: the old values
  stay until D, the new values apply from D until the next existing change (a change
  already planned for a later date is kept). If D is the version's start date the
  version is updated in place, so no empty ranges are produced.
* A *correction* edits the version that contains D in place.
* Hierarchy changes work the same way for the tree's state as of D: the state valid
  on D is replaced for the period [D, next change of the tree).
* Adjacent versions with identical values are merged automatically.
"""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date

from sqlalchemy import Connection, Table, delete, func, insert, select, update

from .db import CODE_MAX, CODE_PATTERN, DESCRIPTION_MAX, TAG_MAX
from .db import portfolio_node as N
from .db import portfolio_node_key as NK
from .db import portfolio_node_tree as T
from .db import portfolio_node_tree_hierarchy as H
from .db import portfolio_node_tree_key as TK
from .ranges import Validity


class NotFound(Exception):
    pass


class Conflict(Exception):
    pass


class InvalidInput(Exception):
    pass


# ---------------------------------------------------------------- input cleaning


def _validity(valid_from: date | None, valid_until: date | None) -> Validity:
    try:
        return Validity(valid_from, valid_until)
    except ValueError as exc:
        raise InvalidInput(str(exc)) from exc


def _clean_name(name: str | None) -> str:
    name = (name or "").strip()
    if not name:
        raise InvalidInput("Name is required.")
    if len(name) > 255:
        raise InvalidInput("Name can be at most 255 characters.")
    return name


def _clean_optional(value: str | None, label: str, max_len: int) -> str | None:
    """Trims an optional text field; empty text is stored as NULL."""
    value = (value or "").strip()
    if len(value) > max_len:
        raise InvalidInput(f"{label} can be at most {max_len} characters.")
    return value or None


def _clean_code(code: str | None) -> str:
    code = (code or "").strip()
    if not code:
        raise InvalidInput("Code (business key) is required.")
    if len(code) > CODE_MAX:
        raise InvalidInput(f"Code can be at most {CODE_MAX} characters.")
    if not re.fullmatch(CODE_PATTERN, code):
        raise InvalidInput("Code may contain only letters A–Z, digits and the characters _ - . (no spaces).")
    return code


def _fmt(d: date | None, open_end: str = "∞") -> str:
    return d.isoformat() if d else open_end


def _fmt_range(v: Validity) -> str:
    return f"{_fmt(v.lower, '−∞')} – {_fmt(v.upper)}"


# ---------------------------------------------------------------- versioned entities


@dataclass(frozen=True)
class Kind:
    label: str
    key: Table
    ver: Table
    id: str
    attrs: tuple[str, ...]  # version columns (besides id and valid_range)
    api_names: tuple[str, ...]  # matching field names in the API

    def clean(self, data: dict) -> dict:
        out = {}
        for col, field in zip(self.attrs, self.api_names):
            if field == "name":
                out[col] = _clean_name(data.get("name"))
            elif field == "description":
                out[col] = _clean_optional(data.get("description"), "Description", DESCRIPTION_MAX)
            elif field == "tag":
                out[col] = _clean_optional(data.get("tag"), "Tag", TAG_MAX)
        return out

    def to_api(self, attrs: dict) -> dict:
        return {field: attrs[col] for col, field in zip(self.attrs, self.api_names)}


NODE = Kind("Node", NK, N, "portfolio_node_id",
            ("portfolio_node_name", "description", "tag"), ("name", "description", "tag"))
TREE = Kind("Tree", TK, T, "portfolio_node_tree_id",
            ("portfolio_node_tree_name", "description"), ("name", "description"))


@dataclass(frozen=True)
class Version:
    validity: Validity
    attrs: dict

    def with_range(self, lower: date | None, upper: date | None) -> "Version":
        return Version(Validity(lower, upper), self.attrs)


def _sort_key(v: Validity) -> date:
    return v.lower or date.min


def _load_versions(conn: Connection, kind: Kind, eid: int | None = None) -> dict[int, list[Version]]:
    q = select(kind.ver)
    if eid is not None:
        q = q.where(kind.ver.c[kind.id] == eid)
    out: dict[int, list[Version]] = defaultdict(list)
    for r in conn.execute(q).mappings():
        out[r[kind.id]].append(Version(r["valid_range"], {a: r[a] for a in kind.attrs}))
    for versions in out.values():
        versions.sort(key=lambda v: _sort_key(v.validity))
    return out


def _versions_of(conn: Connection, kind: Kind, eid: int) -> list[Version]:
    versions = _load_versions(conn, kind, eid).get(eid)
    if not versions:
        raise NotFound(f"{kind.label} {eid} not found.")
    return versions


def _merge(versions: list[Version]) -> list[Version]:
    """Merges adjacent versions that have identical values."""
    out: list[Version] = []
    for v in sorted(versions, key=lambda v: _sort_key(v.validity)):
        if out and out[-1].attrs == v.attrs and out[-1].validity.upper == v.validity.lower:
            out[-1] = out[-1].with_range(out[-1].validity.lower, v.validity.upper)
        else:
            out.append(v)
    return out


def _write_versions(conn: Connection, kind: Kind, eid: int, old: list[Version], new: list[Version]) -> None:
    """Writes only the difference between the old and new version lists."""
    def key(v: Version):
        return (v.validity, tuple(v.attrs[a] for a in kind.attrs))

    old_keys = {key(v) for v in old}
    new_keys = {key(v) for v in new}
    for v in old:
        if key(v) not in new_keys:
            conn.execute(
                delete(kind.ver).where(kind.ver.c[kind.id] == eid, kind.ver.c.valid_range == v.validity)
            )
    rows = [{kind.id: eid, "valid_range": v.validity, **v.attrs} for v in new if key(v) not in old_keys]
    if rows:
        conn.execute(insert(kind.ver), rows)


def _lifespan(versions: list[Version]) -> Validity:
    return Validity(versions[0].validity.lower, versions[-1].validity.upper)


def _index_at(versions: list[Version], day: date) -> int | None:
    for i, v in enumerate(versions):
        if v.validity.contains(day):
            return i
    return None


def _shown_index(versions: list[Version], day: date) -> int:
    """The version valid on `day`, or the nearest one if the entity does not exist on that day."""
    i = _index_at(versions, day)
    if i is not None:
        return i
    first = versions[0].validity.lower
    return 0 if first is not None and day < first else len(versions) - 1


def _require_index(kind: Kind, versions: list[Version], day: date) -> int:
    i = _index_at(versions, day)
    if i is None:
        raise InvalidInput(
            f"The {kind.label.lower()} does not exist on {day} (lifespan {_fmt_range(_lifespan(versions))}). "
            "Change the lifespan first."
        )
    return i


def _apply_change(kind: Kind, versions: list[Version], day: date, attrs: dict) -> tuple[list[Version], Validity]:
    """New values effective from `day` until the next existing change."""
    i = _require_index(kind, versions, day)
    v = versions[i]
    applied = Validity(day, v.validity.upper)
    if v.attrs == attrs:
        return versions, applied
    out = versions[:i]
    if v.validity.lower == day:
        out.append(Version(v.validity, attrs))
    else:
        out.append(v.with_range(v.validity.lower, day))
        out.append(Version(applied, attrs))
    return _merge(out + versions[i + 1:]), applied


def _apply_correction(kind: Kind, versions: list[Version], day: date, attrs: dict) -> tuple[list[Version], Validity]:
    i = _require_index(kind, versions, day)
    v = versions[i]
    out = versions[:i] + [Version(v.validity, attrs)] + versions[i + 1:]
    return _merge(out), v.validity


def _apply_delete_version(kind: Kind, versions: list[Version], day: date) -> list[Version]:
    """Removes the version containing `day`; the neighbouring version takes over its period."""
    i = _require_index(kind, versions, day)
    if len(versions) == 1:
        raise InvalidInput(f"This is the only version of the {kind.label.lower()}; it cannot be removed.")
    v = versions[i]
    out = list(versions)
    if i > 0:
        out[i - 1] = out[i - 1].with_range(out[i - 1].validity.lower, v.validity.upper)
    else:
        out[1] = out[1].with_range(v.validity.lower, out[1].validity.upper)
    del out[i]
    return _merge(out)


def _apply_lifespan(versions: list[Version], span: Validity) -> tuple[list[Version], int]:
    """Moves the start / end of the time series. Versions entirely outside the span are dropped."""
    def overlaps(v: Validity) -> bool:
        return (v.upper is None or span.lower is None or span.lower < v.upper) and (
            v.lower is None or span.upper is None or v.lower < span.upper
        )

    kept = [v for v in versions if overlaps(v.validity)]
    if not kept:
        # The new span lies entirely before or after the current one: keep the nearest values.
        before = span.upper is not None and versions[0].validity.lower is not None and span.upper <= versions[0].validity.lower
        src = versions[0] if before else versions[-1]
        return [Version(span, src.attrs)], len(versions) - 1
    kept[0] = kept[0].with_range(span.lower, kept[0].validity.upper)
    kept[-1] = kept[-1].with_range(kept[-1].validity.lower, span.upper)
    return _merge(kept), len(versions) - len(kept)


def _entity_dict(kind: Kind, eid: int, versions: list[Version], as_of: date) -> dict:
    i = _shown_index(versions, as_of)
    v = versions[i]
    span = _lifespan(versions)
    return {
        "id": eid,
        **kind.to_api(v.attrs),
        # lifespan of the entity
        "valid_from": span.lower,
        "valid_until": span.upper,
        "active": span.contains(as_of),
        # the version shown (valid on as_of, or the nearest one)
        "version_from": v.validity.lower,
        "version_until": v.validity.upper,
        "version_count": len(versions),
        "next_change": versions[i + 1].validity.lower if i + 1 < len(versions) else None,
    }


def _version_list(kind: Kind, versions: list[Version], today: date) -> list[dict]:
    return [
        {
            **kind.to_api(v.attrs),
            "valid_from": v.validity.lower,
            "valid_until": v.validity.upper,
            "current": v.validity.contains(today),
        }
        for v in versions
    ]


def _modify(conn: Connection, kind: Kind, eid: int, fn) -> tuple[list[Version], object]:
    old = _versions_of(conn, kind, eid)
    new, info = fn(old)
    _write_versions(conn, kind, eid, old, new)
    return new, info


def _create_entity(conn: Connection, kind: Kind, key_values: dict, attrs: dict, span: Validity) -> int:
    if kind is NODE:
        eid = conn.execute(insert(NK).values(**key_values).returning(NK.c.portfolio_node_id)).scalar_one()
    else:
        eid = conn.execute(insert(TK).values(**key_values).returning(TK.c.portfolio_node_tree_id)).scalar_one()
    conn.execute(insert(kind.ver).values(**{kind.id: eid, "valid_range": span, **attrs}))
    return eid


# ---------------------------------------------------------------- nodes


def _used_node_ids(conn: Connection, node_id: int | None = None) -> set[int]:
    """Ids of nodes referenced by any hierarchy row (as child or parent, including history)."""
    children = select(H.c.child_node_id.label("id"))
    parents = select(H.c.parent_node_id.label("id")).where(H.c.parent_node_id.is_not(None))
    if node_id is not None:
        children = children.where(H.c.child_node_id == node_id)
        parents = parents.where(H.c.parent_node_id == node_id)
    return set(conn.execute(children.union(parents)).scalars())


def _tree_counts_at(conn: Connection, as_of: date) -> dict[int, int]:
    counts: dict[int, set[int]] = defaultdict(set)
    for tree_id, child, v in conn.execute(select(H.c.portfolio_node_tree_id, H.c.child_node_id, H.c.valid_range)):
        if v.contains(as_of):
            counts[child].add(tree_id)
    return {k: len(v) for k, v in counts.items()}


def _node_dict(eid: int, code: str, versions: list[Version], as_of: date, tree_count: int) -> dict:
    return {
        **_entity_dict(NODE, eid, versions, as_of),
        "code": code,
        "tree_count": tree_count,
    }


def list_nodes(conn: Connection, as_of: date) -> list[dict]:
    versions = _load_versions(conn, NODE)
    codes = dict(conn.execute(select(NK.c.portfolio_node_id, NK.c.portfolio_node_code)).all())
    usage = _tree_counts_at(conn, as_of)
    out = [
        _node_dict(eid, codes[eid], versions[eid], as_of, usage.get(eid, 0))
        for eid in codes
        if eid in versions
    ]
    out.sort(key=lambda n: (n["name"].lower(), n["id"]))
    return out


def get_node(conn: Connection, node_id: int, as_of: date) -> dict:
    code = conn.execute(select(NK.c.portfolio_node_code).where(NK.c.portfolio_node_id == node_id)).scalar()
    if code is None:
        raise NotFound(f"Node {node_id} not found.")
    versions = _versions_of(conn, NODE, node_id)
    usage = _tree_counts_at(conn, as_of).get(node_id, 0)
    return _node_dict(node_id, code, versions, as_of, usage)


def node_versions(conn: Connection, node_id: int, today: date) -> list[dict]:
    return _version_list(NODE, _versions_of(conn, NODE, node_id), today)


def _ensure_code_unique(conn: Connection, code: str, node_id: int | None = None) -> None:
    query = select(NK.c.portfolio_node_id).where(func.upper(NK.c.portfolio_node_code) == code.upper())
    if node_id is not None:
        query = query.where(NK.c.portfolio_node_id != node_id)
    other = conn.execute(query).scalar()
    if other is not None:
        versions = _load_versions(conn, NODE, other).get(other)
        name = versions[-1].attrs["portfolio_node_name"] if versions else "?"
        raise Conflict(
            f"Code '{code}' is already used by node '{name}' (#{other}). "
            "Codes are unique (case-insensitive) across all nodes, also ended ones."
        )


def _set_code(conn: Connection, node_id: int, code: str | None) -> None:
    if code is None:
        return
    code = _clean_code(code)
    current = conn.execute(select(NK.c.portfolio_node_code).where(NK.c.portfolio_node_id == node_id)).scalar()
    if current is None:
        raise NotFound(f"Node {node_id} not found.")
    if code == current:
        return
    _ensure_code_unique(conn, code, node_id)
    conn.execute(update(NK).where(NK.c.portfolio_node_id == node_id).values(portfolio_node_code=code))


def create_node(conn: Connection, data: dict, as_of: date) -> dict:
    code = _clean_code(data.get("code"))
    attrs = NODE.clean(data)
    span = _validity(data.get("valid_from"), data.get("valid_until"))
    _ensure_code_unique(conn, code)
    eid = _create_entity(conn, NODE, {"portfolio_node_code": code}, attrs, span)
    return get_node(conn, eid, span.lower or as_of)


def _retro_warning(day: date, today: date) -> list[str]:
    return [f"The change is retroactive: it rewrites the history from {day}."] if day < today else []


def update_node(conn: Connection, node_id: int, data: dict, today: date) -> dict:
    """Changes the node's values effective from `effective_from` (or corrects that version)."""
    day = data.get("effective_from") or today
    attrs = NODE.clean(data)
    _set_code(conn, node_id, data.get("code"))
    apply = _apply_correction if data.get("mode") == "correct" else _apply_change
    _, applied = _modify(conn, NODE, node_id, lambda old: apply(NODE, old, day, attrs))
    node = get_node(conn, node_id, day)
    return {**node, "applied_from": applied.lower, "applied_until": applied.upper,
            "warnings": _retro_warning(day, today) if data.get("mode") != "correct" else []}


def _usage_outside(conn: Connection, node_id: int, span: Validity, as_of: date) -> list[str]:
    """Hierarchy rows of the node that fall (partly) outside the node's lifespan."""
    trees = _tree_names(conn, as_of)
    out = []
    rows = conn.execute(
        select(H.c.portfolio_node_tree_id, H.c.valid_range).where(
            (H.c.child_node_id == node_id) | (H.c.parent_node_id == node_id)
        )
    ).all()
    for tree_id, v in rows:
        starts_before = span.lower is not None and (v.lower is None or v.lower < span.lower)
        ends_after = span.upper is not None and (v.upper is None or v.upper > span.upper)
        if starts_before or ends_after:
            out.append(f"Tree '{trees.get(tree_id, tree_id)}' uses the node during {_fmt_range(v)}, "
                       f"outside its lifespan {_fmt_range(span)}.")
    return sorted(set(out))


def set_node_lifespan(conn: Connection, node_id: int, data: dict, as_of: date) -> dict:
    span = _validity(data.get("valid_from"), data.get("valid_until"))
    _, dropped = _modify(conn, NODE, node_id, lambda old: _apply_lifespan(old, span))
    warnings = [f"{dropped} version(s) outside the new lifespan were removed."] if dropped else []
    warnings += _usage_outside(conn, node_id, span, as_of)
    return {**get_node(conn, node_id, as_of), "warnings": warnings}


def delete_node_version(conn: Connection, node_id: int, day: date, as_of: date) -> dict:
    _modify(conn, NODE, node_id, lambda old: (_apply_delete_version(NODE, old, day), None))
    return get_node(conn, node_id, as_of)


def delete_node(conn: Connection, node_id: int) -> None:
    if _used_node_ids(conn, node_id):
        raise Conflict(
            "The node is used in tree hierarchies (including history), so it cannot be deleted. "
            "End its lifespan instead."
        )
    conn.execute(delete(N).where(N.c.portfolio_node_id == node_id))
    res = conn.execute(delete(NK).where(NK.c.portfolio_node_id == node_id))
    if res.rowcount == 0:
        raise NotFound(f"Node {node_id} not found.")


def node_usage(conn: Connection, node_id: int, as_of: date) -> list[dict]:
    get_node(conn, node_id, as_of)
    names = _tree_names(conn, as_of)
    tree_ids = {
        tree_id
        for tree_id, v in conn.execute(
            select(H.c.portfolio_node_tree_id, H.c.valid_range).where(H.c.child_node_id == node_id)
        )
        if v.contains(as_of)
    }
    return sorted(({"id": t, "name": names.get(t, f"#{t}")} for t in tree_ids), key=lambda t: t["name"].lower())


# ---------------------------------------------------------------- trees


def _tree_names(conn: Connection, as_of: date) -> dict[int, str]:
    return {
        eid: versions[_shown_index(versions, as_of)].attrs["portfolio_node_tree_name"]
        for eid, versions in _load_versions(conn, TREE).items()
    }


def _node_counts_at(conn: Connection, as_of: date) -> dict[int, int]:
    counts: dict[int, int] = defaultdict(int)
    for tree_id, v in conn.execute(select(H.c.portfolio_node_tree_id, H.c.valid_range)):
        if v.contains(as_of):
            counts[tree_id] += 1
    return counts


def list_trees(conn: Connection, as_of: date) -> list[dict]:
    counts = _node_counts_at(conn, as_of)
    out = [
        {**_entity_dict(TREE, eid, versions, as_of), "node_count": counts.get(eid, 0)}
        for eid, versions in _load_versions(conn, TREE).items()
    ]
    out.sort(key=lambda t: (t["name"].lower(), t["id"]))
    return out


def get_tree(conn: Connection, tree_id: int, as_of: date) -> dict:
    versions = _versions_of(conn, TREE, tree_id)
    return {**_entity_dict(TREE, tree_id, versions, as_of), "node_count": _node_counts_at(conn, as_of).get(tree_id, 0)}


def tree_versions(conn: Connection, tree_id: int, today: date) -> list[dict]:
    return _version_list(TREE, _versions_of(conn, TREE, tree_id), today)


def create_tree(conn: Connection, data: dict, as_of: date) -> dict:
    attrs = TREE.clean(data)
    span = _validity(data.get("valid_from"), data.get("valid_until"))
    eid = _create_entity(conn, TREE, {}, attrs, span)
    return get_tree(conn, eid, span.lower or as_of)


def update_tree(conn: Connection, tree_id: int, data: dict, today: date) -> dict:
    day = data.get("effective_from") or today
    attrs = TREE.clean(data)
    apply = _apply_correction if data.get("mode") == "correct" else _apply_change
    _, applied = _modify(conn, TREE, tree_id, lambda old: apply(TREE, old, day, attrs))
    return {**get_tree(conn, tree_id, day), "applied_from": applied.lower, "applied_until": applied.upper,
            "warnings": _retro_warning(day, today) if data.get("mode") != "correct" else []}


def set_tree_lifespan(conn: Connection, tree_id: int, data: dict, as_of: date) -> dict:
    span = _validity(data.get("valid_from"), data.get("valid_until"))
    _, dropped = _modify(conn, TREE, tree_id, lambda old: _apply_lifespan(old, span))
    warnings = [f"{dropped} version(s) outside the new lifespan were removed."] if dropped else []
    return {**get_tree(conn, tree_id, as_of), "warnings": warnings}


def delete_tree_version(conn: Connection, tree_id: int, day: date, as_of: date) -> dict:
    _modify(conn, TREE, tree_id, lambda old: (_apply_delete_version(TREE, old, day), None))
    return get_tree(conn, tree_id, as_of)


def delete_tree(conn: Connection, tree_id: int) -> None:
    conn.execute(delete(H).where(H.c.portfolio_node_tree_id == tree_id))
    conn.execute(delete(T).where(T.c.portfolio_node_tree_id == tree_id))
    res = conn.execute(delete(TK).where(TK.c.portfolio_node_tree_id == tree_id))
    if res.rowcount == 0:
        raise NotFound(f"Tree {tree_id} not found.")


# ---------------------------------------------------------------- hierarchy


@dataclass(frozen=True)
class HRow:
    child: int
    parent: int | None
    order: int
    validity: Validity

    @property
    def position(self) -> tuple:
        return (self.parent, self.order)


def _tree_rows(conn: Connection, tree_id: int) -> list[HRow]:
    return [
        HRow(r.child_node_id, r.parent_node_id, r.child_sort_order, r.valid_range)
        for r in conn.execute(select(H).where(H.c.portfolio_node_tree_id == tree_id))
    ]


def _fingerprint(rows: list[HRow]) -> str:
    """Version tag of the tree's whole hierarchy time series (optimistic locking)."""
    parts = sorted(f"{r.child}:{r.parent}:{r.order}:{r.validity.to_text()}" for r in rows)
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]


def _change_points(rows: list[HRow]) -> list[date]:
    return sorted({d for r in rows for d in (r.validity.lower, r.validity.upper) if d is not None})


def _period(rows: list[HRow], day: date) -> Validity:
    """The period around `day` during which the tree's hierarchy does not change."""
    points = _change_points(rows)
    lower = max((p for p in points if p <= day), default=None)
    upper = min((p for p in points if p > day), default=None)
    return Validity(lower, upper)


def _merge_rows(rows: list[HRow]) -> list[HRow]:
    """Merges adjacent rows of the same node that have the same position."""
    by_child: dict[int, list[HRow]] = defaultdict(list)
    for r in rows:
        by_child[r.child].append(r)
    out: list[HRow] = []
    for child_rows in by_child.values():
        merged: list[HRow] = []
        for r in sorted(child_rows, key=lambda r: _sort_key(r.validity)):
            prev = merged[-1] if merged else None
            if prev and prev.position == r.position and prev.validity.upper == r.validity.lower:
                merged[-1] = replace(prev, validity=Validity(prev.validity.lower, r.validity.upper))
            else:
                merged.append(r)
        out.extend(merged)
    return out


def _write_rows(conn: Connection, tree_id: int, old: list[HRow], new: list[HRow]) -> None:
    """Writes the difference between the tree's old and new hierarchy rows."""
    old_set, new_set = set(old), set(new)
    for r in old:
        if r not in new_set:
            conn.execute(
                delete(H).where(
                    H.c.portfolio_node_tree_id == tree_id,
                    H.c.child_node_id == r.child,
                    H.c.valid_range == r.validity,
                )
            )
    new_rows = [
        {
            "portfolio_node_tree_id": tree_id,
            "parent_node_id": r.parent,
            "child_node_id": r.child,
            "child_sort_order": r.order,
            "valid_range": r.validity,
        }
        for r in new
        if r not in old_set
    ]
    if new_rows:
        conn.execute(insert(H), new_rows)


def _row_dict(r: HRow) -> dict:
    return {
        "child_node_id": r.child,
        "parent_node_id": r.parent,
        "child_sort_order": r.order,
        "valid_from": r.validity.lower,
        "valid_until": r.validity.upper,
    }


def get_hierarchy(conn: Connection, tree_id: int, as_of: date, today: date) -> dict:
    tree = get_tree(conn, tree_id, as_of)
    rows = _tree_rows(conn, tree_id)
    period = _period(rows, as_of)
    current = [r for r in rows if r.validity.contains(as_of)]
    return {
        "tree": tree,
        "as_of": as_of,
        "version": _fingerprint(rows),
        # The state shown is valid during this period; saving changes it from as_of until period_until.
        "period_from": period.lower,
        "period_until": period.upper,
        "change_dates": _change_points(rows),
        "items": [
            {
                "child_node_id": r.child,
                "parent_node_id": r.parent,
                "child_sort_order": r.order,
                "valid_from": r.validity.lower,
                "valid_until": r.validity.upper,
            }
            for r in sorted(current, key=lambda r: (r.parent or 0, r.order, r.child))
        ],
    }


def hierarchy_history(conn: Connection, tree_id: int, today: date) -> list[dict]:
    _versions_of(conn, TREE, tree_id)
    items = [
        {
            "child_node_id": r.child,
            "parent_node_id": r.parent,
            "child_sort_order": r.order,
            "valid_from": r.validity.lower,
            "valid_until": r.validity.upper,
            "active": r.validity.contains(today),
        }
        for r in _tree_rows(conn, tree_id)
    ]
    items.sort(key=lambda i: (i["valid_from"] or date.min, i["child_node_id"]), reverse=True)
    return items


@dataclass
class HierarchyItem:
    child_node_id: int
    parent_node_id: int | None
    child_sort_order: int


def _validate_hierarchy(conn: Connection, items: list[HierarchyItem]) -> None:
    children = [i.child_node_id for i in items]
    if len(children) != len(set(children)):
        dup = sorted({c for c in children if children.count(c) > 1})
        raise InvalidInput(f"A node can appear in a tree only once (duplicates: {dup}).")
    child_set = set(children)
    parent_of = {i.child_node_id: i.parent_node_id for i in items}
    for i in items:
        if i.parent_node_id == i.child_node_id:
            raise InvalidInput(f"Node {i.child_node_id} cannot be its own parent.")
        if i.parent_node_id is not None and i.parent_node_id not in child_set:
            raise InvalidInput(f"Parent {i.parent_node_id} is not in the tree.")
    for start in children:
        seen = set()
        node = start
        while node is not None:
            if node in seen:
                raise InvalidInput("The hierarchy contains a cycle.")
            seen.add(node)
            node = parent_of.get(node)
    if child_set:
        existing = set(
            conn.execute(select(NK.c.portfolio_node_id).where(NK.c.portfolio_node_id.in_(child_set))).scalars()
        )
        missing = sorted(child_set - existing)
        if missing:
            raise InvalidInput(f"Nodes not found: {missing}")


def save_hierarchy(
    conn: Connection,
    tree_id: int,
    items: list[HierarchyItem],
    expected_version: str | None,
    effective_from: date,
    today: date,
) -> dict:
    """Saves the tree's hierarchy as it should be from `effective_from` on.

    The state valid on `effective_from` is replaced for the period
    [effective_from, next existing change of the tree); later planned changes are kept.
    Rows of unchanged nodes are left untouched.
    """
    day = effective_from
    tree_versions_ = _versions_of(conn, TREE, tree_id)
    _validate_hierarchy(conn, items)

    rows = _tree_rows(conn, tree_id)
    if expected_version is not None and expected_version != _fingerprint(rows):
        raise Conflict("The tree hierarchy has been changed elsewhere since you opened it. Reload the tree.")

    window = Validity(day, _period(rows, day).upper)
    desired = {i.child_node_id: (i.parent_node_id, i.child_sort_order) for i in items}
    current = {r.child: r for r in rows if r.validity.contains(day)}

    out: list[HRow] = []
    for r in rows:
        if r.child in current and current[r.child] is r and desired.get(r.child) != r.position:
            # Cut the window out of the row: keep the part before and after it.
            if r.validity.lower is None or r.validity.lower < day:
                out.append(replace(r, validity=Validity(r.validity.lower, day)))
            if window.upper is not None and (r.validity.upper is None or r.validity.upper > window.upper):
                out.append(replace(r, validity=Validity(window.upper, r.validity.upper)))
        else:
            out.append(r)
    for child, (parent, order) in desired.items():
        if child not in current or current[child].position != (parent, order):
            out.append(HRow(child, parent, order, window))
    out = _merge_rows(out)
    _write_rows(conn, tree_id, rows, out)

    added = [c for c in desired if c not in current]
    removed = [c for c in current if c not in desired]
    moved = [c for c in desired if c in current and current[c].position != desired[c]]

    # Warnings: nodes that do not exist for the whole period, retroactive change, tree lifespan
    warnings = _retro_warning(day, today) if (added or removed or moved) else []
    if _index_at(tree_versions_, day) is None:
        warnings.append(f"The tree itself is not valid on {day}.")
    node_versions_ = _load_versions(conn, NODE)
    codes = dict(conn.execute(select(NK.c.portfolio_node_id, NK.c.portfolio_node_code)).all())
    for child in desired:
        span = _lifespan(node_versions_[child])
        covers_start = span.lower is None or span.lower <= day
        covers_end = span.upper is None or (window.upper is not None and span.upper >= window.upper)
        if not (covers_start and covers_end):
            name = node_versions_[child][_shown_index(node_versions_[child], day)].attrs["portfolio_node_name"]
            warnings.append(
                f"Node '{name}' ({codes[child]}) is not valid for the whole period {_fmt_range(window)} "
                f"(node lifespan {_fmt_range(span)})."
            )

    final = _tree_rows(conn, tree_id)
    return {
        "added": len(added),
        "removed": len(removed),
        "moved": len(moved),
        "unchanged": len(desired) - len(added) - len(moved),
        "applied_from": window.lower,
        "applied_until": window.upper,
        "version": _fingerprint(final),
        "warnings": warnings,
    }



def _node_labels(conn: Connection) -> dict[int, str]:
    versions = _load_versions(conn, NODE)
    codes = dict(conn.execute(select(NK.c.portfolio_node_id, NK.c.portfolio_node_code)).all())
    return {
        eid: f"'{vs[-1].attrs['portfolio_node_name']}' ({codes[eid]})" for eid, vs in versions.items() if eid in codes
    }


def _check_timeline(rows: list[HRow], span: Validity, label) -> None:
    """Checks that the hierarchy is a valid tree on every date of `span`: each parent is in the
    tree when its child is, and there are no cycles. The state only changes at row boundaries."""
    start = span.lower or date.min
    points = {start} | {p for p in _change_points(rows) if span.contains(p) and p > start}
    for day in sorted(points):
        parent_of = {r.child: r.parent for r in rows if r.validity.contains(day)}
        shown = "the beginning" if day == date.min else str(day)
        for child, parent in parent_of.items():
            if parent is not None and parent not in parent_of:
                raise InvalidInput(
                    f"On {shown} node {label(child)} would be under {label(parent)}, "
                    f"which is not in the tree then. Change the validity of that row first."
                )
        for begin in parent_of:
            seen, node = set(), begin
            while node is not None:
                if node in seen:
                    raise InvalidInput(f"On {shown} the hierarchy would contain a cycle (node {label(begin)}).")
                seen.add(node)
                node = parent_of.get(node)


def set_row_validity(
    conn: Connection,
    tree_id: int,
    child_node_id: int,
    row_from: date | None,
    row_until: date | None,
    new_from: date | None,
    new_until: date | None,
    expected_version: str | None,
    today: date,
) -> dict:
    """Changes the validity of one hierarchy row (a node's position in the tree for a period).

    A row of the same node that is directly adjacent to the edited row is shortened if the
    new period overlaps it; any other overlap is rejected. Rows are only moved in time, so
    the parent and sort order stay as they are.
    """
    row = _validity(row_from, row_until)
    new = _validity(new_from, new_until)
    tree_versions_ = _versions_of(conn, TREE, tree_id)
    rows = _tree_rows(conn, tree_id)
    if expected_version is not None and expected_version != _fingerprint(rows):
        raise Conflict("The tree hierarchy has been changed elsewhere since you opened it. Reload the tree.")
    target = next((r for r in rows if r.child == child_node_id and r.validity == row), None)
    if target is None:
        raise NotFound(f"Hierarchy row of node {child_node_id} valid {_fmt_range(row)} not found in tree {tree_id}.")
    labels = _node_labels(conn)
    label = lambda eid: labels.get(eid, f"#{eid}")  # noqa: E731

    old = target.validity
    edited = replace(target, validity=new)
    out: list[HRow] = []
    adjusted: list[HRow] = []
    for r in rows:
        if r is target:
            out.append(edited)
            continue
        if r.child != child_node_id or not _overlaps(r.validity, new):
            out.append(r)
            continue
        # Overlap with another row of the same node: shorten a directly adjacent one.
        try:
            if r.validity.upper is not None and r.validity.upper == old.lower and new.lower is not None:
                shortened = replace(r, validity=Validity(r.validity.lower, new.lower))
            elif r.validity.lower is not None and r.validity.lower == old.upper and new.upper is not None:
                shortened = replace(r, validity=Validity(new.upper, r.validity.upper))
            else:
                raise ValueError
        except ValueError:
            raise InvalidInput(
                f"The new period {_fmt_range(new)} overlaps the row of the same node valid "
                f"{_fmt_range(r.validity)}. A node can have only one position in a tree at a time."
            ) from None
        out.append(shortened)
        adjusted.append(shortened)

    affected = Validity(
        None if old.lower is None or new.lower is None else min(old.lower, new.lower),
        None if old.upper is None or new.upper is None else max(old.upper, new.upper),
    )
    _check_timeline(out, affected, label)

    out = _merge_rows(out)
    _write_rows(conn, tree_id, rows, out)

    warnings = [f"Row valid {_fmt_range(a.validity)} of the same node was shortened." for a in adjusted]
    # The earliest date on which the tree's state changes (None = from the beginning of time).
    moved_bounds = []
    if old.lower != new.lower:
        moved_bounds.append(None if old.lower is None or new.lower is None else min(old.lower, new.lower))
    if old.upper != new.upper:
        moved_bounds.append(min(d for d in (old.upper, new.upper) if d is not None))
    if None in moved_bounds or min(moved_bounds) < today:
        warnings.append("The change is retroactive: it rewrites the history of the tree.")
    tree_span = _lifespan(tree_versions_)
    if not _covers(tree_span, new):
        warnings.append(f"The tree itself is not valid for the whole period {_fmt_range(new)} "
                        f"(tree lifespan {_fmt_range(tree_span)}).")
    node_span = _lifespan(_versions_of(conn, NODE, child_node_id))
    if not _covers(node_span, new):
        warnings.append(f"Node {label(child_node_id)} is not valid for the whole period {_fmt_range(new)} "
                        f"(node lifespan {_fmt_range(node_span)}).")

    final = _tree_rows(conn, tree_id)
    current = next((r for r in final if r.child == child_node_id and _covers(r.validity, new)), edited)
    return {"row": _row_dict(current), "version": _fingerprint(final), "warnings": warnings}


def _overlaps(a: Validity, b: Validity) -> bool:
    return (a.upper is None or b.lower is None or b.lower < a.upper) and (
        b.upper is None or a.lower is None or a.lower < b.upper
    )


def _covers(outer: Validity, inner: Validity) -> bool:
    lower_ok = outer.lower is None or (inner.lower is not None and outer.lower <= inner.lower)
    upper_ok = outer.upper is None or (inner.upper is not None and inner.upper <= outer.upper)
    return lower_ok and upper_ok
