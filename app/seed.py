"""Demo data for test use: an investment portfolio hierarchy (only loaded into an empty database).

The main tree "Investment Portfolio" has branches of different depth (2–4 levels):

    Total Portfolio                                   level 1
    ├── Equities                                      level 2
    │   ├── Developed Markets                         level 3
    │   │   ├── North America / Europe / Japan ...    level 4
    │   ├── Emerging Markets
    │   │   └── Asia ex Japan / Latin America / EMEA
    │   └── Nordic Equities                           (3 levels)
    ├── Fixed Income
    │   ├── Government Bonds
    │   │   └── Euro Government Bonds / US Treasuries
    │   ├── Investment Grade Credit                   (3 levels)
    │   └── High Yield                                (3 levels)
    ├── Alternatives
    │   ├── Real Estate
    │   │   └── Direct Real Estate / Real Estate Funds
    │   ├── Private Equity                            (3 levels)
    │   └── Hedge Funds                               (3 levels)
    └── Cash & Equivalents                            (2 levels)

History and planned changes are included as well (relative to today):

* "Frontier Markets" was part of the tree until 90 days ago, when the node was retired.
* "Europe ex Nordics" was called "Europe" until 200 days ago (node versions).
* "Emerging Markets" got a new description 30 days ago.
* "Hedge Funds" will be renamed "Absolute Return" in 30 days (planned version).
* "Infrastructure" will be added under Alternatives in 30 days (planned hierarchy change).
* The "Risk Reporting" tree got a new description 60 days ago (tree versions).
"""

from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import Connection, func, insert, select

from .db import portfolio_node as N
from .db import portfolio_node_key as NK
from .db import portfolio_node_tree as T
from .db import portfolio_node_tree_key as TK
from .db import portfolio_node_tree_hierarchy as H
from .ranges import Validity

# (child, parent) in display order
PORTFOLIO_TREE = [
    ("Total Portfolio", None),
    ("Equities", "Total Portfolio"),
    ("Developed Markets", "Equities"),
    ("North America", "Developed Markets"),
    ("Europe ex Nordics", "Developed Markets"),
    ("Japan", "Developed Markets"),
    ("Pacific ex Japan", "Developed Markets"),
    ("Emerging Markets", "Equities"),
    ("Asia ex Japan", "Emerging Markets"),
    ("Latin America", "Emerging Markets"),
    ("EMEA", "Emerging Markets"),
    ("Nordic Equities", "Equities"),
    ("Fixed Income", "Total Portfolio"),
    ("Government Bonds", "Fixed Income"),
    ("Euro Government Bonds", "Government Bonds"),
    ("US Treasuries", "Government Bonds"),
    ("Investment Grade Credit", "Fixed Income"),
    ("High Yield", "Fixed Income"),
    ("Alternatives", "Total Portfolio"),
    ("Real Estate", "Alternatives"),
    ("Direct Real Estate", "Real Estate"),
    ("Real Estate Funds", "Real Estate"),
    ("Private Equity", "Alternatives"),
    ("Hedge Funds", "Alternatives"),
    ("Cash & Equivalents", "Total Portfolio"),
]

RISK_TREE = [
    ("Equities", None),
    ("Developed Markets", "Equities"),
    ("Emerging Markets", "Equities"),
    ("Fixed Income", None),
    ("Government Bonds", "Fixed Income"),
    ("Investment Grade Credit", "Fixed Income"),
    ("High Yield", "Fixed Income"),
    ("Alternatives", None),
]

# Nodes that exist but are not in any tree (visible in the editor's node palette)
UNUSED_NODES = ["Infrastructure", "Private Debt", "Commodities", "Inflation-Linked Bonds"]

# Historical node: was in the tree under Emerging Markets until it was retired
RETIRED_NODE = ("Frontier Markets", "Emerging Markets")


# name -> (tag, description)
NODE_INFO = {
    "Total Portfolio": ("total", "All investments of the portfolio."),
    "Equities": ("asset-class", "Listed equity investments."),
    "Developed Markets": ("sub-asset-class", "Equities in developed markets outside the Nordics."),
    "North America": ("region", "US and Canadian equities."),
    "Europe ex Nordics": ("region", "European equities excluding the Nordic countries."),
    "Japan": ("region", "Japanese equities."),
    "Pacific ex Japan": ("region", "Australia, New Zealand, Hong Kong and Singapore."),
    "Emerging Markets": ("sub-asset-class", "Equities in emerging markets."),
    "Asia ex Japan": ("region", "Emerging Asian equities, e.g. China, India, Taiwan and Korea."),
    "Latin America": ("region", "Brazil, Mexico, Chile and other Latin American markets."),
    "EMEA": ("region", "Emerging Europe, Middle East and Africa."),
    "Frontier Markets": ("region", "Retired: frontier markets were merged into the other emerging market regions."),
    "Nordic Equities": ("sub-asset-class", "Finnish, Swedish, Norwegian and Danish equities."),
    "Fixed Income": ("asset-class", "Interest rate and credit investments."),
    "Government Bonds": ("sub-asset-class", "Bonds issued by sovereign states."),
    "Euro Government Bonds": ("segment", "Euro area sovereign bonds."),
    "US Treasuries": ("segment", "US government bonds."),
    "Investment Grade Credit": ("sub-asset-class", "Corporate bonds rated BBB- or higher."),
    "High Yield": ("sub-asset-class", "Corporate bonds rated below investment grade."),
    "Inflation-Linked Bonds": ("sub-asset-class", "Bonds whose principal is linked to inflation."),
    "Alternatives": ("asset-class", "Unlisted and alternative investments."),
    "Real Estate": ("sub-asset-class", "Real estate investments."),
    "Direct Real Estate": ("segment", "Directly owned properties."),
    "Real Estate Funds": ("segment", "Investments through real estate funds."),
    "Private Equity": ("sub-asset-class", "Unlisted company investments through PE funds."),
    "Hedge Funds": ("sub-asset-class", "Absolute return strategies."),
    "Infrastructure": ("sub-asset-class", "Energy, transport and utility infrastructure."),
    "Private Debt": ("sub-asset-class", "Direct lending and other unlisted credit."),
    "Commodities": ("sub-asset-class", "Commodity futures and related instruments."),
    "Cash & Equivalents": ("asset-class", "Bank deposits and money market instruments."),
}

# name -> business key (portfolio_node_code)
NODE_CODES = {
    "Total Portfolio": "TOTAL",
    "Equities": "EQ",
    "Developed Markets": "EQ_DM",
    "North America": "EQ_DM_NA",
    "Europe ex Nordics": "EQ_DM_EUR",
    "Japan": "EQ_DM_JP",
    "Pacific ex Japan": "EQ_DM_PAC",
    "Emerging Markets": "EQ_EM",
    "Asia ex Japan": "EQ_EM_ASIA",
    "Latin America": "EQ_EM_LATAM",
    "EMEA": "EQ_EM_EMEA",
    "Frontier Markets": "EQ_EM_FM",
    "Nordic Equities": "EQ_NORDIC",
    "Fixed Income": "FI",
    "Government Bonds": "FI_GOV",
    "Euro Government Bonds": "FI_GOV_EUR",
    "US Treasuries": "FI_GOV_UST",
    "Investment Grade Credit": "FI_IG",
    "High Yield": "FI_HY",
    "Inflation-Linked Bonds": "FI_ILB",
    "Alternatives": "ALT",
    "Real Estate": "ALT_RE",
    "Direct Real Estate": "ALT_RE_DIRECT",
    "Real Estate Funds": "ALT_RE_FUND",
    "Private Equity": "ALT_PE",
    "Hedge Funds": "ALT_HF",
    "Infrastructure": "ALT_INFRA",
    "Private Debt": "ALT_PD",
    "Commodities": "ALT_COMM",
    "Cash & Equivalents": "CASH",
}

# Node versions: name -> (days from today, values). EARLIER_VALUES apply before that day,
# PLANNED_VALUES from that day on; otherwise the node has the values from NODE_INFO.
EARLIER_VALUES = {
    "Europe ex Nordics": (-200, {"portfolio_node_name": "Europe", "description": "European equities."}),
    "Emerging Markets": (-30, {"description": "Emerging market equities."}),
}
PLANNED_VALUES = {
    "Hedge Funds": (30, {"portfolio_node_name": "Absolute Return",
                         "description": "Absolute return strategies, including hedge funds."}),
}

TREE_INFO = {
    "Investment Portfolio": "Strategic asset allocation hierarchy used for portfolio reporting.",
    "Risk Reporting": "Simplified hierarchy for risk reports.",
    "New Empty Tree": "An empty tree for trying out the editor.",
}


def _rows(tree_id: int, edges, ids: dict[str, int], validity: Validity) -> list[dict]:
    order: dict[str | None, int] = {}
    rows = []
    for child, parent in edges:
        order[parent] = order.get(parent, 0) + 1
        rows.append(
            {
                "portfolio_node_tree_id": tree_id,
                "parent_node_id": ids[parent] if parent else None,
                "child_node_id": ids[child],
                "child_sort_order": order[parent],
                "valid_range": validity,
            }
        )
    return rows


def seed_if_empty(conn: Connection, today: date) -> None:
    if conn.execute(select(func.count()).select_from(NK)).scalar_one():
        return
    start = today - timedelta(days=365)
    retired_on = today - timedelta(days=90)
    planned_on = today + timedelta(days=30)
    forever = Validity(start, None)

    def add_node(name: str, span: Validity) -> int:
        node_id = conn.execute(
            insert(NK).values(portfolio_node_code=NODE_CODES[name]).returning(NK.c.portfolio_node_id)
        ).scalar_one()
        tag, description = NODE_INFO.get(name, (None, None))
        values = {"portfolio_node_name": name, "tag": tag, "description": description}
        versions = [(span.lower, span.upper, values)]
        if name in EARLIER_VALUES:
            days, earlier = EARLIER_VALUES[name]
            switch = today + timedelta(days=days)
            versions = [(span.lower, switch, {**values, **earlier}), (switch, span.upper, values)]
        if name in PLANNED_VALUES:
            days, later = PLANNED_VALUES[name]
            switch = today + timedelta(days=days)
            versions = [(span.lower, switch, values), (switch, span.upper, {**values, **later})]
        conn.execute(
            insert(N),
            [{"portfolio_node_id": node_id, "valid_range": Validity(lo, hi), **v} for lo, hi, v in versions],
        )
        return node_id

    def add_tree(name: str, span: Validity, earlier_description: tuple[int, str] | None = None) -> int:
        tree_id = conn.execute(insert(TK).values().returning(TK.c.portfolio_node_tree_id)).scalar_one()
        versions = [(span.lower, span.upper, TREE_INFO.get(name))]
        if earlier_description:
            switch = today + timedelta(days=earlier_description[0])
            versions = [(span.lower, switch, earlier_description[1]), (switch, span.upper, TREE_INFO.get(name))]
        conn.execute(
            insert(T),
            [
                {"portfolio_node_tree_id": tree_id, "portfolio_node_tree_name": name,
                 "valid_range": Validity(lo, hi), "description": d}
                for lo, hi, d in versions
            ],
        )
        return tree_id

    ids: dict[str, int] = {}
    for name, _ in PORTFOLIO_TREE:
        ids[name] = add_node(name, forever)
    for name in UNUSED_NODES:
        ids[name] = add_node(name, forever)
    retired_name, retired_parent = RETIRED_NODE
    ids[retired_name] = add_node(retired_name, Validity(start, retired_on))

    portfolio_id = add_tree("Investment Portfolio", forever)
    conn.execute(insert(H), _rows(portfolio_id, PORTFOLIO_TREE, ids, forever))
    # History: Frontier Markets was the last child of Emerging Markets until it was retired.
    em_children = sum(1 for _, p in PORTFOLIO_TREE if p == retired_parent)
    conn.execute(
        insert(H).values(
            portfolio_node_tree_id=portfolio_id,
            parent_node_id=ids[retired_parent],
            child_node_id=ids[retired_name],
            child_sort_order=em_children + 1,
            valid_range=Validity(start, retired_on),
        )
    )
    # Planned change: Infrastructure becomes the last child of Alternatives.
    alt_children = sum(1 for _, p in PORTFOLIO_TREE if p == "Alternatives")
    conn.execute(
        insert(H).values(
            portfolio_node_tree_id=portfolio_id,
            parent_node_id=ids["Alternatives"],
            child_node_id=ids["Infrastructure"],
            child_sort_order=alt_children + 1,
            valid_range=Validity(planned_on, None),
        )
    )

    risk_id = add_tree("Risk Reporting", forever, (-60, "Hierarchy for risk reports."))
    conn.execute(insert(H), _rows(risk_id, RISK_TREE, ids, forever))

    add_tree("New Empty Tree", Validity(today, None))
