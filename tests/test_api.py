import re
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app import main
from app.config import Settings, IN_MEMORY_URL
from app import db as store
from app.ranges import Validity


def make_settings(seed: bool) -> Settings:
    return Settings(
        database_url=IN_MEMORY_URL, db_schema=None,
        seed_demo_data=seed, pool_size=1, echo=False,
    )


@pytest.fixture
def clock(monkeypatch):
    """Controllable 'today' for the API."""
    state = {"today": date(2026, 6, 1)}
    monkeypatch.setattr(main, "today", lambda: state["today"])
    return state


@pytest.fixture
def client(clock):
    with TestClient(main.create_app(make_settings(seed=False))) as c:
        yield c


def mk(client, kind, name, **kw):
    if kind == "nodes":
        kw.setdefault("code", re.sub(r"[^A-Za-z0-9]+", "_", name).upper())
    r = client.post(f"/api/{kind}", json={"name": name, **kw})
    assert r.status_code == 201, r.text
    return r.json()


def items_of(h):
    return sorted(
        (i["child_node_id"], i["parent_node_id"], i["child_sort_order"]) for i in h["items"]
    )


# ------------------------------------------------------------ ranges

def test_validity_json_roundtrip():
    v = Validity(date(2024, 1, 1), None)
    assert v.to_text() == "[2024-01-01,)"
    assert v.to_json() == {"valid_from": "2024-01-01", "valid_until": None}
    assert Validity.from_json(v.to_json()) == v
    assert Validity.from_json({"valid_from": None, "valid_until": "2025-01-01"}) == Validity(None, date(2025, 1, 1))
    with pytest.raises(ValueError):
        Validity(date(2025, 1, 1), date(2025, 1, 1))


# ------------------------------------------------------------ event store

def all_events(client):
    with client.app.state.db.transaction() as conn:
        return [dict(r) for r in conn.execute(store.events.select().order_by(text("rowid"))).mappings()]


def test_changes_are_appended_as_snapshot_events(client):
    n = mk(client, "nodes", "A", code="A1")
    client.put(f"/api/nodes/{n['id']}", json={"name": "A renamed", "code": "A2", "effective_from": "2026-09-01"})
    evs = [e for e in all_events(client) if e["entity_type"] == "portfolio_node"]
    # one event per change (code change + new version), nothing updated in place
    assert [e["payload"]["rev"] for e in evs] == [1, 2, 3]
    assert all(e["source"] == "portfolio-hierarchies" and e["schema_version"] == 1 for e in evs)
    assert evs[0]["payload"] == {"id": n["id"], "rev": 1, "code": "A1", "versions": [
        {"valid_from": None, "valid_until": None, "name": "A", "description": None, "tag": None}]}
    last = evs[-1]["payload"]
    assert last["code"] == "A2" and [v["name"] for v in last["versions"]] == ["A", "A renamed"]
    # deleting appends a tombstone; the id is not reused
    assert client.delete(f"/api/nodes/{n['id']}").status_code == 204
    assert all_events(client)[-1]["payload"] == {"id": n["id"], "rev": 4, "deleted": True}
    assert client.get(f"/api/nodes/{n['id']}").status_code == 404
    assert client.get("/api/nodes").json() == []
    assert mk(client, "nodes", "B", code="A1")["id"] == n["id"] + 1  # the code is free again


def test_hierarchy_and_tree_deletion_events(client):
    t = mk(client, "trees", "T")
    a = mk(client, "nodes", "A")
    client.put(f"/api/trees/{t['id']}/hierarchy", json={"effective_from": "2026-06-01",
               "items": [{"child_node_id": a["id"], "child_sort_order": 1}]})
    h = [e["payload"] for e in all_events(client) if e["entity_type"] == "portfolio_node_tree_hierarchy"]
    assert h == [{"id": t["id"], "rev": 1, "rows": [{"child_node_id": a["id"], "parent_node_id": None,
                                                     "child_sort_order": 1, "valid_from": "2026-06-01", "valid_until": None}]}]
    # saving the same state again appends nothing
    client.put(f"/api/trees/{t['id']}/hierarchy", json={"effective_from": "2026-06-01",
               "items": [{"child_node_id": a["id"], "child_sort_order": 1}]})
    assert sum(e["entity_type"] == "portfolio_node_tree_hierarchy" for e in all_events(client)) == 1
    assert client.delete(f"/api/trees/{t['id']}").status_code == 204
    tail = [(e["entity_type"], e["payload"]) for e in all_events(client)[-2:]]
    assert tail == [("portfolio_node_tree_hierarchy", {"id": t["id"], "rev": 2, "deleted": True}),
                    ("portfolio_node_tree", {"id": t["id"], "rev": 2, "deleted": True})]
    assert client.get("/api/nodes").json()[0]["tree_count"] == 0
    assert client.delete(f"/api/nodes/{a['id']}").status_code == 204  # no longer used


def test_events_of_other_sources_and_types_are_ignored(client):
    with client.app.state.db.transaction(write=True) as conn:
        conn.execute(store.events.insert(), [
            {"entity_type": "order", "source": "shop", "payload": {"id": 1, "rev": 1, "total": 5}},
            {"entity_type": "portfolio_node", "source": "someone-else",
             "payload": {"id": 1, "rev": 9, "code": "X", "versions": []}},
        ])
    assert client.get("/api/nodes").json() == []
    assert mk(client, "nodes", "Mine", code="X")["id"] == 1


# ------------------------------------------------------------ nodes & trees

def versions(client, kind, eid):
    return [(v["valid_from"], v["valid_until"], v["name"]) for v in client.get(f"/api/{kind}/{eid}/versions").json()]


def test_node_crud(client):
    n = mk(client, "nodes", "Equities", valid_from="2026-01-01")
    assert n["active"] and n["valid_until"] is None and n["version_count"] == 1
    r = client.put(f"/api/nodes/{n['id']}/lifespan", json={"valid_from": "2026-01-01", "valid_until": "2026-03-01"})
    assert r.json()["active"] is False and r.json()["valid_until"] == "2026-03-01"
    assert client.put(f"/api/nodes/{n['id']}/lifespan", json={"valid_from": "2026-05-01", "valid_until": "2026-04-01"}).status_code == 422
    assert client.post("/api/nodes", json={"name": "   ", "code": "C1"}).status_code == 422
    assert client.delete(f"/api/nodes/{n['id']}").status_code == 204
    assert client.get(f"/api/nodes/{n['id']}").status_code == 404


def test_description_and_tag(client):
    n = mk(client, "nodes", "Equities", description="  Listed equities ", tag="asset-class")
    assert (n["description"], n["tag"]) == ("Listed equities", "asset-class")
    # Empty strings are stored as NULL; omitted fields are cleared (the new version replaces all values)
    r = client.put(f"/api/nodes/{n['id']}", json={"name": "Equities", "description": "", "tag": "  "}).json()
    assert (r["description"], r["tag"]) == (None, None)
    assert client.post("/api/nodes", json={"name": "x", "code": "X", "tag": "t" * 101}).status_code == 422
    assert client.post("/api/nodes", json={"name": "x", "code": "X", "description": "d" * 2001}).status_code == 422

    t = mk(client, "trees", "T", description="Reporting tree")
    assert t["description"] == "Reporting tree" and "tag" not in t
    assert client.get("/api/trees").json()[0]["description"] == "Reporting tree"


def test_node_attribute_versions(client):
    """Changing values effective from a date builds a time series of versions."""
    n = mk(client, "nodes", "Europe", valid_from="2026-01-01")
    url = f"/api/nodes/{n['id']}"

    # Rename from 2026-07-01 (future): the old name stays until then
    r = client.put(url, json={"name": "Europe ex Nordics", "effective_from": "2026-07-01"}).json()
    assert (r["applied_from"], r["applied_until"], r["warnings"]) == ("2026-07-01", None, [])
    assert versions(client, "nodes", n["id"]) == [
        ("2026-01-01", "2026-07-01", "Europe"), ("2026-07-01", None, "Europe ex Nordics")]
    assert client.get(url).json()["name"] == "Europe"  # today is 2026-06-01
    assert client.get(url, params={"as_of": "2026-07-01"}).json()["name"] == "Europe ex Nordics"
    assert client.get(url).json()["next_change"] == "2026-07-01"
    assert [x["name"] for x in client.get("/api/nodes", params={"as_of": "2026-08-01"}).json()] == ["Europe ex Nordics"]

    # A change before the planned one applies only until it (the planned change is kept)
    r = client.put(url, json={"name": "European Equities", "effective_from": "2026-03-01"}).json()
    assert (r["applied_from"], r["applied_until"]) == ("2026-03-01", "2026-07-01")
    assert len(r["warnings"]) == 1 and "retroactive" in r["warnings"][0]
    assert versions(client, "nodes", n["id"]) == [
        ("2026-01-01", "2026-03-01", "Europe"),
        ("2026-03-01", "2026-07-01", "European Equities"),
        ("2026-07-01", None, "Europe ex Nordics")]

    # Change on a version's start date updates it in place (no empty ranges)
    client.put(url, json={"name": "Europe ex Nordic", "effective_from": "2026-07-01"})
    assert versions(client, "nodes", n["id"])[-1] == ("2026-07-01", None, "Europe ex Nordic")

    # Correction: edits the version valid on the date in place
    client.put(url, json={"name": "Europe ex Nordics", "effective_from": "2026-08-15", "mode": "correct"})
    assert versions(client, "nodes", n["id"])[-1] == ("2026-07-01", None, "Europe ex Nordics")

    # Reverting the middle version to the earlier values merges adjacent identical versions
    client.put(url, json={"name": "Europe", "effective_from": "2026-04-01", "mode": "correct"})
    assert versions(client, "nodes", n["id"]) == [
        ("2026-01-01", "2026-07-01", "Europe"), ("2026-07-01", None, "Europe ex Nordics")]

    # Removing a version: the previous version takes over its period
    client.delete(f"{url}/versions/2026-07-01")
    assert versions(client, "nodes", n["id"]) == [("2026-01-01", None, "Europe")]
    assert client.delete(f"{url}/versions/2026-07-01").status_code == 422  # the only version

    # No change outside the lifespan
    assert client.put(url, json={"name": "x", "effective_from": "2025-12-01"}).status_code == 422


def test_node_lifespan(client):
    n = mk(client, "nodes", "A", valid_from="2026-01-01")
    url = f"/api/nodes/{n['id']}"
    client.put(url, json={"name": "B", "effective_from": "2026-05-01"})
    client.put(url, json={"name": "C", "effective_from": "2026-09-01"})
    # Ending the node before the last version drops it
    r = client.put(f"{url}/lifespan", json={"valid_from": "2026-01-01", "valid_until": "2026-08-01"}).json()
    assert "1 version(s)" in r["warnings"][0]
    assert versions(client, "nodes", n["id"]) == [("2026-01-01", "2026-05-01", "A"), ("2026-05-01", "2026-08-01", "B")]
    # Extending both ends stretches the first and last version
    client.put(f"{url}/lifespan", json={"valid_from": None, "valid_until": None})
    assert versions(client, "nodes", n["id"]) == [(None, "2026-05-01", "A"), ("2026-05-01", None, "B")]


def test_tree_versions(client):
    t = mk(client, "trees", "Risk", valid_from="2026-01-01", description="old")
    r = client.put(f"/api/trees/{t['id']}", json={"name": "Risk Reporting", "description": "new",
                                                    "effective_from": "2026-06-01"}).json()
    assert r["name"] == "Risk Reporting" and r["version_count"] == 2
    assert client.get(f"/api/trees/{t['id']}", params={"as_of": "2026-05-31"}).json()["description"] == "old"
    assert [x["name"] for x in client.get("/api/trees", params={"as_of": "2026-02-01"}).json()] == ["Risk"]
    assert versions(client, "trees", t["id"]) == [("2026-01-01", "2026-06-01", "Risk"), ("2026-06-01", None, "Risk Reporting")]


def test_business_key_validation_and_uniqueness(client):
    n = mk(client, "nodes", "North America", code="EQ_DM_NA")
    assert n["code"] == "EQ_DM_NA" and "code_locked" not in n
    for bad in ["", "   ", "has space", "ä", "x" * 101]:
        assert client.post("/api/nodes", json={"name": "N", "code": bad}).status_code == 422, bad
    assert client.post("/api/nodes", json={"name": "N"}).status_code == 422  # required
    # unique case-insensitively, also against ended nodes
    client.put(f"/api/nodes/{n['id']}/lifespan", json={"valid_until": "2026-06-01"})
    r = client.post("/api/nodes", json={"name": "N", "code": "eq_dm_na"})
    assert r.status_code == 409 and "North America" in r.json()["detail"]
    other = mk(client, "nodes", "Other", code="OTHER")
    assert client.put(f"/api/nodes/{other['id']}", json={"name": "Other", "code": "Eq_Dm_Na"}).status_code == 409
    # surrounding whitespace is trimmed
    assert mk(client, "nodes", "Trim", code="  TRIM.1-a ")["code"] == "TRIM.1-a"
    # the code is not versioned: a dated change keeps one code for all versions
    client.put(f"/api/nodes/{other['id']}", json={"name": "Other 2", "code": "OTHER2", "effective_from": "2026-09-01"})
    assert client.get(f"/api/nodes/{other['id']}", params={"as_of": "2026-01-01"}).json()["code"] == "OTHER2"


def test_business_key_can_be_changed_when_used_in_hierarchy(client, clock):
    t = mk(client, "trees", "T")
    n = mk(client, "nodes", "Japan", code="EQ_JP")
    other = mk(client, "nodes", "Other", code="OTHER")
    body = {"name": "Japan", "code": "EQ_DM_JP"}
    r = client.put(f"/api/nodes/{n['id']}", json=body)
    assert r.status_code == 200 and r.json()["code"] == "EQ_DM_JP"
    client.put(f"/api/trees/{t['id']}/hierarchy", json={"items": [{"child_node_id": n["id"], "child_sort_order": 1}]})
    # still changeable once the node is used in a tree
    r = client.put(f"/api/nodes/{n['id']}", json={**body, "code": "JP"})
    assert r.status_code == 200 and r.json()["code"] == "JP"
    assert client.get(f"/api/nodes/{n['id']}").json()["code"] == "JP"
    # uniqueness is still enforced
    assert client.put(f"/api/nodes/{n['id']}", json={**body, "code": "other"}).status_code == 409
    # the old code is free again
    assert client.put(f"/api/nodes/{other['id']}", json={"name": "Other", "code": "EQ_DM_JP"}).status_code == 200
    # omitting the code keeps it
    assert client.put(f"/api/nodes/{n['id']}", json={"name": "Japan Equities"}).json()["code"] == "JP"
    # also changeable after the node is removed from the tree (history refers to it)
    clock["today"] = date(2026, 6, 10)
    client.put(f"/api/trees/{t['id']}/hierarchy", json={"items": []})
    assert client.put(f"/api/nodes/{n['id']}", json={**body, "code": "JP2"}).json()["code"] == "JP2"


def test_cannot_delete_node_used_in_tree(client):
    t = mk(client, "trees", "T")
    n = mk(client, "nodes", "A")
    client.put(f"/api/trees/{t['id']}/hierarchy", json={"items": [{"child_node_id": n["id"], "child_sort_order": 1}]})
    assert client.delete(f"/api/nodes/{n['id']}").status_code == 409
    assert client.get("/api/nodes").json()[0]["tree_count"] == 1
    assert client.delete(f"/api/trees/{t['id']}").status_code == 204
    assert client.delete(f"/api/nodes/{n['id']}").status_code == 204


# ------------------------------------------------------------ hierarchy

def test_hierarchy_validation(client):
    t = mk(client, "trees", "T")
    a, b = mk(client, "nodes", "A"), mk(client, "nodes", "B")
    url = f"/api/trees/{t['id']}/hierarchy"
    bad = [
        [{"child_node_id": a["id"], "child_sort_order": 1}, {"child_node_id": a["id"], "child_sort_order": 2}],
        [{"child_node_id": a["id"], "parent_node_id": a["id"], "child_sort_order": 1}],
        [{"child_node_id": a["id"], "parent_node_id": b["id"], "child_sort_order": 1}],
        [{"child_node_id": a["id"], "parent_node_id": b["id"], "child_sort_order": 1},
         {"child_node_id": b["id"], "parent_node_id": a["id"], "child_sort_order": 1}],
        [{"child_node_id": 999, "child_sort_order": 1}],
    ]
    for items in bad:
        assert client.put(url, json={"items": items}).status_code == 422, items


def test_hierarchy_versioning(client, clock):
    t = mk(client, "trees", "T", valid_from="2026-01-01")
    root, x, y = (mk(client, "nodes", n, valid_from="2026-01-01")["id"] for n in ("Root", "X", "Y"))
    url = f"/api/trees/{t['id']}/hierarchy"

    v1 = [
        {"child_node_id": root, "child_sort_order": 1},
        {"child_node_id": x, "parent_node_id": root, "child_sort_order": 1},
        {"child_node_id": y, "parent_node_id": root, "child_sort_order": 2},
    ]
    r = client.put(url, json={"items": v1}).json()
    assert (r["added"], r["applied_from"], r["applied_until"]) == (3, "2026-06-01", None)

    # Same day: swapping order replaces the rows created today (no empty ranges)
    h = client.get(url).json()
    v2 = [v1[0], {**v1[1], "child_sort_order": 2}, {**v1[2], "child_sort_order": 1}]
    r = client.put(url, json={"version": h["version"], "items": v2}).json()
    assert (r["unchanged"], r["moved"]) == (1, 2)
    assert len(client.get(f"/api/trees/{t['id']}/history").json()) == 3

    # Ten days later: move Y under X -> old row closed, new one inserted
    clock["today"] = date(2026, 6, 11)
    h = client.get(url).json()
    v3 = [v1[0], {**v1[1], "child_sort_order": 1}, {"child_node_id": y, "parent_node_id": x, "child_sort_order": 1}]
    r = client.put(url, json={"version": h["version"], "items": v3}).json()
    assert (r["unchanged"], r["moved"]) == (1, 2)

    # The past state is still available
    past = client.get(url, params={"as_of": "2026-06-05"}).json()
    assert items_of(past) == sorted([(root, None, 1), (x, root, 2), (y, root, 1)])
    assert (past["period_from"], past["period_until"]) == ("2026-06-01", "2026-06-11")
    now = client.get(url).json()
    assert items_of(now) == sorted([(root, None, 1), (x, root, 1), (y, x, 1)])
    assert now["change_dates"] == ["2026-06-01", "2026-06-11"]

    hist = client.get(f"/api/trees/{t['id']}/history").json()
    closed = [r for r in hist if r["valid_until"] == "2026-06-11"]
    assert len(closed) == 2 and all(r["valid_from"] == "2026-06-01" for r in closed)

    # Removing a node created today deletes its row
    r = client.put(url, json={"version": now["version"], "items": v3[:2]}).json()
    assert r["removed"] == 1
    assert len(client.get(url).json()["items"]) == 2
    assert not [h for h in client.get(f"/api/trees/{t['id']}/history").json() if h["child_node_id"] == y and h["valid_from"] == "2026-06-11"]


def test_hierarchy_change_effective_from_a_date(client):
    t = mk(client, "trees", "T", valid_from="2026-01-01")
    a, b, c = (mk(client, "nodes", n, valid_from="2026-01-01")["id"] for n in ("A", "B", "C"))
    url = f"/api/trees/{t['id']}/hierarchy"
    base = [{"child_node_id": a, "child_sort_order": 1}, {"child_node_id": b, "parent_node_id": a, "child_sort_order": 1}]
    client.put(url, json={"items": base, "effective_from": "2026-01-01"})

    # Planned change: C is added under A from 2026-09-01 (today is 2026-06-01)
    planned = base + [{"child_node_id": c, "parent_node_id": a, "child_sort_order": 2}]
    r = client.put(url, json={"items": planned, "effective_from": "2026-09-01"}).json()
    assert (r["added"], r["applied_from"], r["applied_until"], r["warnings"]) == (1, "2026-09-01", None, [])
    assert len(client.get(url).json()["items"]) == 2
    assert len(client.get(url, params={"as_of": "2026-09-01"}).json()["items"]) == 3

    # A change from today applies until the planned change, which is kept
    h = client.get(url).json()
    assert (h["period_from"], h["period_until"]) == ("2026-01-01", "2026-09-01")
    moved = [{"child_node_id": a, "child_sort_order": 1}, {"child_node_id": b, "child_sort_order": 2}]
    r = client.put(url, json={"version": h["version"], "items": moved}).json()
    assert (r["moved"], r["applied_from"], r["applied_until"]) == (1, "2026-06-01", "2026-09-01")
    assert items_of(client.get(url).json()) == sorted([(a, None, 1), (b, None, 2)])
    assert items_of(client.get(url, params={"as_of": "2026-09-01"}).json()) == sorted([(a, None, 1), (b, a, 1), (c, a, 2)])
    assert items_of(client.get(url, params={"as_of": "2026-05-31"}).json()) == sorted([(a, None, 1), (b, a, 1)])

    # Retroactive change gets a warning; reverting merges the rows back into one
    h = client.get(url).json()
    r = client.put(url, json={"version": h["version"], "items": base, "effective_from": "2026-06-01"}).json()
    assert r["warnings"] == []  # effective today -> not retroactive
    b_rows = [x for x in client.get(f"/api/trees/{t['id']}/history").json() if x["child_node_id"] == b]
    assert [(x["valid_from"], x["valid_until"]) for x in b_rows] == [("2026-01-01", None)]
    h = client.get(url).json()
    r = client.put(url, json={"version": h["version"], "items": base[:1], "effective_from": "2026-03-01"}).json()
    assert any("retroactive" in w for w in r["warnings"])

    # A node that does not exist for the whole period gives a warning
    short = mk(client, "nodes", "Short", valid_from="2026-01-01", valid_until="2026-12-01")["id"]
    h = client.get(url).json()
    r = client.put(url, json={"version": h["version"], "items": planned + [{"child_node_id": short, "child_sort_order": 2}],
                              "effective_from": "2026-09-01"}).json()
    assert any("Short" in w for w in r["warnings"])


def test_parallel_requests_do_not_break_in_memory_lock(client):
    from concurrent.futures import ThreadPoolExecutor

    t = mk(client, "trees", "T")
    urls = ["/api/nodes", "/api/trees", f"/api/trees/{t['id']}/hierarchy", f"/api/trees/{t['id']}/history"] * 10
    with ThreadPoolExecutor(max_workers=8) as pool:
        codes = list(pool.map(lambda u: client.get(u).status_code, urls))
    assert codes == [200] * len(urls)
    mk(client, "nodes", "still works")


def test_optimistic_locking(client):
    t = mk(client, "trees", "T")
    a = mk(client, "nodes", "A")["id"]
    url = f"/api/trees/{t['id']}/hierarchy"
    old = client.get(url).json()["version"]
    client.put(url, json={"version": old, "items": [{"child_node_id": a, "child_sort_order": 1}]})
    r = client.put(url, json={"version": old, "items": []})
    assert r.status_code == 409


def test_seed_data_has_branches_of_depth_2_to_4(clock):
    with TestClient(main.create_app(make_settings(seed=True))) as c:
        trees = {t["name"]: t for t in c.get("/api/trees").json()}
        url = f"/api/trees/{trees['Investment Portfolio']['id']}/hierarchy"
        h = c.get(url).json()
        parent = {i["child_node_id"]: i["parent_node_id"] for i in h["items"]}
        leaves = set(parent) - set(parent.values())

        def depth(n):
            return 1 if parent[n] is None else 1 + depth(parent[n])

        assert {depth(l) for l in leaves} == {2, 3, 4}
        day = lambda d: (clock["today"] + timedelta(days=d)).isoformat()
        # History: a retired node existed in the tree 100 days ago; a planned addition in 30 days
        assert len(c.get(url, params={"as_of": day(-100)}).json()["items"]) == len(h["items"]) + 1
        assert len(c.get(url, params={"as_of": day(30)}).json()["items"]) == len(h["items"]) + 1
        names = lambda d: {n["code"]: n["name"] for n in c.get("/api/nodes", params={"as_of": day(d)}).json()}
        assert (names(-300)["EQ_DM_EUR"], names(0)["EQ_DM_EUR"]) == ("Europe", "Europe ex Nordics")
        assert (names(0)["ALT_HF"], names(30)["ALT_HF"]) == ("Hedge Funds", "Absolute Return")
        assert c.get(f"/api/trees/{trees['Risk Reporting']['id']}/versions").json()[0]["description"] == "Hierarchy for risk reports."


# ------------------------------------------------------------ hierarchy row validity

def put_hier(client, tree_id, items, day):
    r = client.put(f"/api/trees/{tree_id}/hierarchy", json={"effective_from": day, "items": [
        {"child_node_id": c, "parent_node_id": p, "child_sort_order": i + 1} for i, (c, p) in enumerate(items)]})
    assert r.status_code == 200, r.text


def rows_of(client, tree_id, node_id):
    hist = client.get(f"/api/trees/{tree_id}/history").json()
    return sorted(((r["valid_from"], r["valid_until"], r["parent_node_id"]) for r in hist if r["child_node_id"] == node_id),
                  key=lambda r: r[0] or "")


def set_validity(client, tree_id, node_id, row, new, **kw):
    return client.put(f"/api/trees/{tree_id}/hierarchy/row-validity", json={
        "child_node_id": node_id, "row_valid_from": row[0], "row_valid_until": row[1],
        "valid_from": new[0], "valid_until": new[1], **kw})


def test_row_validity_can_be_set_and_changed_later(client):
    t = mk(client, "trees", "T")
    a = mk(client, "nodes", "A")
    put_hier(client, t["id"], [(a["id"], None)], "2026-06-01")
    assert rows_of(client, t["id"], a["id"]) == [("2026-06-01", None, None)]
    # set both ends
    r = set_validity(client, t["id"], a["id"], ("2026-06-01", None), ("2026-03-01", "2026-12-01"))
    assert r.status_code == 200, r.text
    assert r.json()["row"]["valid_from"] == "2026-03-01" and r.json()["row"]["valid_until"] == "2026-12-01"
    assert any("retroactive" in w for w in r.json()["warnings"])
    assert rows_of(client, t["id"], a["id"]) == [("2026-03-01", "2026-12-01", None)]
    # and change again later, back to open-ended (only the future end moves: not retroactive)
    r = set_validity(client, t["id"], a["id"], ("2026-03-01", "2026-12-01"), ("2026-03-01", None))
    assert r.status_code == 200 and rows_of(client, t["id"], a["id"]) == [("2026-03-01", None, None)]
    assert not any("retroactive" in w for w in r.json()["warnings"])
    # the hierarchy as of a date reflects it
    h = client.get(f"/api/trees/{t['id']}/hierarchy", params={"as_of": "2026-04-01"}).json()
    assert items_of(h) == [(a["id"], None, 1)]
    # invalid ranges
    assert set_validity(client, t["id"], a["id"], ("2026-03-01", None), ("2026-05-01", "2026-05-01")).status_code == 422


def test_row_validity_keeps_parents_and_children_consistent(client):
    t = mk(client, "trees", "T")
    a, b = mk(client, "nodes", "A"), mk(client, "nodes", "B")
    put_hier(client, t["id"], [(a["id"], None), (b["id"], a["id"])], "2026-06-01")
    # the child cannot start before its parent is in the tree
    r = set_validity(client, t["id"], b["id"], ("2026-06-01", None), ("2026-01-01", None))
    assert r.status_code == 422 and "'A'" in r.json()["detail"]
    # the parent cannot end while the child is still under it
    r = set_validity(client, t["id"], a["id"], ("2026-06-01", None), ("2026-06-01", "2026-09-01"))
    assert r.status_code == 422 and "'B'" in r.json()["detail"]
    # ending the child first, then the parent, works
    assert set_validity(client, t["id"], b["id"], ("2026-06-01", None), ("2026-06-01", "2026-09-01")).status_code == 200
    assert set_validity(client, t["id"], a["id"], ("2026-06-01", None), ("2026-06-01", "2026-09-01")).status_code == 200
    assert client.get(f"/api/trees/{t['id']}/hierarchy", params={"as_of": "2026-09-01"}).json()["items"] == []


def test_row_validity_shortens_adjacent_row_and_rejects_other_overlaps(client):
    t = mk(client, "trees", "T")
    p, q, x = mk(client, "nodes", "P"), mk(client, "nodes", "Q"), mk(client, "nodes", "X")
    put_hier(client, t["id"], [(p["id"], None), (q["id"], None), (x["id"], p["id"])], "2026-06-01")
    put_hier(client, t["id"], [(p["id"], None), (q["id"], None), (x["id"], q["id"])], "2026-09-01")
    assert rows_of(client, t["id"], x["id"]) == [("2026-06-01", "2026-09-01", p["id"]), ("2026-09-01", None, q["id"])]
    # move the move date earlier: the previous position is shortened
    r = set_validity(client, t["id"], x["id"], ("2026-09-01", None), ("2026-08-01", None))
    assert r.status_code == 200 and any("shortened" in w for w in r.json()["warnings"])
    assert rows_of(client, t["id"], x["id"]) == [("2026-06-01", "2026-08-01", p["id"]), ("2026-08-01", None, q["id"])]
    # swallowing the whole previous row is not allowed
    r = set_validity(client, t["id"], x["id"], ("2026-08-01", None), ("2026-05-01", None))
    assert r.status_code == 422 and "overlaps" in r.json()["detail"]
    # a gap is fine: the node is simply not in the tree in between
    assert set_validity(client, t["id"], x["id"], ("2026-06-01", "2026-08-01"), ("2026-06-01", "2026-07-01")).status_code == 200
    in_gap = client.get(f"/api/trees/{t['id']}/hierarchy", params={"as_of": "2026-07-15"}).json()
    assert sorted(i["child_node_id"] for i in in_gap["items"]) == sorted([p["id"], q["id"]])


def test_row_validity_not_found_and_optimistic_locking(client):
    t = mk(client, "trees", "T")
    a = mk(client, "nodes", "A")
    put_hier(client, t["id"], [(a["id"], None)], "2026-06-01")
    assert set_validity(client, t["id"], a["id"], ("2026-01-01", None), ("2026-02-01", None)).status_code == 404
    r = set_validity(client, t["id"], a["id"], ("2026-06-01", None), ("2026-05-01", None), version="stale")
    assert r.status_code == 409
    version = client.get(f"/api/trees/{t['id']}/hierarchy").json()["version"]
    r = set_validity(client, t["id"], a["id"], ("2026-06-01", None), ("2026-05-01", None), version=version)
    assert r.status_code == 200 and r.json()["version"] != version
