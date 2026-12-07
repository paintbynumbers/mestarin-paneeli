"""FastAPI application: REST API + static user interface."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import repository as repo
from .config import Settings, load_settings
from .db import CODE_MAX, DESCRIPTION_MAX, TAG_MAX, Database

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


class TreeCreate(BaseModel):
    name: str = Field(..., max_length=255)
    valid_from: date | None = Field(None, description="Start of the lifespan (inclusive); empty = unbounded.")
    valid_until: date | None = Field(None, description="End of the lifespan (exclusive); empty = unbounded.")
    description: str | None = Field(None, max_length=DESCRIPTION_MAX)


class NodeCreate(TreeCreate):
    code: str = Field(..., max_length=CODE_MAX, description="Business key, unique case-insensitively.")
    tag: str | None = Field(None, max_length=TAG_MAX)


class TreeChange(BaseModel):
    name: str = Field(..., max_length=255)
    description: str | None = Field(None, max_length=DESCRIPTION_MAX)
    effective_from: date | None = Field(
        None, description="change: the new values apply from this date (default today) until the next "
        "existing change. correct: the version valid on this date is corrected in place."
    )
    mode: Literal["change", "correct"] = "change"


class NodeChange(TreeChange):
    code: str | None = Field(None, max_length=CODE_MAX, description="Business key (not versioned). Omit to keep.")
    tag: str | None = Field(None, max_length=TAG_MAX)


class LifespanIn(BaseModel):
    valid_from: date | None = None
    valid_until: date | None = None


class HierarchyItemIn(BaseModel):
    child_node_id: int
    parent_node_id: int | None = None
    child_sort_order: int


class RowValidityIn(BaseModel):
    version: str | None = Field(None, description="The version value from GET; prevents overwriting concurrent changes.")
    child_node_id: int
    row_valid_from: date | None = Field(None, description="Current valid_from of the row to change (null = unbounded).")
    row_valid_until: date | None = Field(None, description="Current valid_until of the row to change (null = unbounded).")
    valid_from: date | None = Field(None, description="New valid_from (null = unbounded).")
    valid_until: date | None = Field(None, description="New valid_until (null = unbounded).")


class HierarchyIn(BaseModel):
    version: str | None = Field(None, description="The version value from GET; prevents overwriting concurrent changes.")
    effective_from: date | None = Field(None, description="Date from which the hierarchy applies (default today).")
    items: list[HierarchyItemIn]


def today() -> date:
    return date.today()


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    database = Database(settings)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        database.prepare()
        if settings.seed_demo_data:
            from .seed import seed_if_empty

            with database.transaction(write=True) as conn:
                seed_if_empty(conn, today())
        yield
        database.dispose()

    app = FastAPI(title="Portfolio Hierarchies", lifespan=lifespan)
    app.state.db = database

    def tx(fn, *args):
        """Runs fn(conn, *args) in one transaction.

        Called inside the (sync) endpoint so that the whole transaction – and the
        in-memory database lock – stays on a single worker thread. A yield dependency
        would run its setup and teardown on different threads.
        """
        with database.transaction() as c:
            return fn(c, *args)

    def wtx(fn, *args):
        """Like tx, for changes: writers are serialized, so checks see the latest state."""
        with database.transaction(write=True) as c:
            return fn(c, *args)

    @app.exception_handler(repo.NotFound)
    async def _nf(_r: Request, exc: repo.NotFound):
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @app.exception_handler(repo.Conflict)
    async def _cf(_r: Request, exc: repo.Conflict):
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(repo.InvalidInput)
    async def _ii(_r: Request, exc: repo.InvalidInput):
        return JSONResponse(status_code=422, content={"detail": str(exc)})

    # ------------------------------------------------------------ info
    @app.get("/api/info")
    def info():
        return {
            "database": settings.display_url,
            "in_memory": settings.in_memory,
            "dialect": database.engine.dialect.name,
            "today": today(),
        }

    # ------------------------------------------------------------ nodes
    @app.get("/api/nodes")
    def list_nodes(as_of: date | None = None):
        return tx(repo.list_nodes, as_of or today())

    @app.post("/api/nodes", status_code=201)
    def create_node(body: NodeCreate):
        return wtx(repo.create_node, body.model_dump(), today())

    @app.get("/api/nodes/{node_id}")
    def get_node(node_id: int, as_of: date | None = None):
        return tx(repo.get_node, node_id, as_of or today())

    @app.put("/api/nodes/{node_id}")
    def update_node(node_id: int, body: NodeChange):
        return wtx(repo.update_node, node_id, body.model_dump(), today())

    @app.put("/api/nodes/{node_id}/lifespan")
    def set_node_lifespan(node_id: int, body: LifespanIn, as_of: date | None = None):
        return wtx(repo.set_node_lifespan, node_id, body.model_dump(), as_of or today())

    @app.get("/api/nodes/{node_id}/versions")
    def node_versions(node_id: int):
        return tx(repo.node_versions, node_id, today())

    @app.delete("/api/nodes/{node_id}/versions/{day}")
    def delete_node_version(node_id: int, day: date, as_of: date | None = None):
        return wtx(repo.delete_node_version, node_id, day, as_of or today())

    @app.delete("/api/nodes/{node_id}", status_code=204)
    def delete_node(node_id: int):
        wtx(repo.delete_node, node_id)

    @app.get("/api/nodes/{node_id}/usage")
    def node_usage(node_id: int, as_of: date | None = None):
        return tx(repo.node_usage, node_id, as_of or today())

    # ------------------------------------------------------------ trees
    @app.get("/api/trees")
    def list_trees(as_of: date | None = None):
        return tx(repo.list_trees, as_of or today())

    @app.post("/api/trees", status_code=201)
    def create_tree(body: TreeCreate):
        return wtx(repo.create_tree, body.model_dump(), today())

    @app.get("/api/trees/{tree_id}")
    def get_tree(tree_id: int, as_of: date | None = None):
        return tx(repo.get_tree, tree_id, as_of or today())

    @app.put("/api/trees/{tree_id}")
    def update_tree(tree_id: int, body: TreeChange):
        return wtx(repo.update_tree, tree_id, body.model_dump(), today())

    @app.put("/api/trees/{tree_id}/lifespan")
    def set_tree_lifespan(tree_id: int, body: LifespanIn, as_of: date | None = None):
        return wtx(repo.set_tree_lifespan, tree_id, body.model_dump(), as_of or today())

    @app.get("/api/trees/{tree_id}/versions")
    def tree_versions(tree_id: int):
        return tx(repo.tree_versions, tree_id, today())

    @app.delete("/api/trees/{tree_id}/versions/{day}")
    def delete_tree_version(tree_id: int, day: date, as_of: date | None = None):
        return wtx(repo.delete_tree_version, tree_id, day, as_of or today())

    @app.delete("/api/trees/{tree_id}", status_code=204)
    def delete_tree(tree_id: int):
        wtx(repo.delete_tree, tree_id)

    # ------------------------------------------------------------ hierarchy
    @app.get("/api/trees/{tree_id}/hierarchy")
    def get_hierarchy(tree_id: int, as_of: date | None = None):
        t = today()
        return tx(repo.get_hierarchy, tree_id, as_of or t, t)

    @app.put("/api/trees/{tree_id}/hierarchy")
    def save_hierarchy(tree_id: int, body: HierarchyIn):
        t = today()
        items = [repo.HierarchyItem(i.child_node_id, i.parent_node_id, i.child_sort_order) for i in body.items]
        return wtx(repo.save_hierarchy, tree_id, items, body.version, body.effective_from or t, t)

    @app.put("/api/trees/{tree_id}/hierarchy/row-validity")
    def set_row_validity(tree_id: int, body: RowValidityIn):
        return wtx(
            repo.set_row_validity, tree_id, body.child_node_id, body.row_valid_from, body.row_valid_until,
            body.valid_from, body.valid_until, body.version, today(),
        )

    @app.get("/api/trees/{tree_id}/history")
    def hierarchy_history(tree_id: int):
        return tx(repo.hierarchy_history, tree_id, today())

    # ------------------------------------------------------------ user interface
    @app.middleware("http")
    async def no_stale_ui(request: Request, call_next):
        # Revalidate UI files on every load so browsers pick up new versions (ETag keeps it cheap).
        response = await call_next(request)
        if request.url.path == "/" or request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/api/{rest:path}", include_in_schema=False)
    def api_not_found(rest: str):
        raise HTTPException(404, "Unknown API endpoint.")

    return app


app = create_app()
