"""FastAPI application and HTTP API for DocScan."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from docscan.config import (
    AppConfig,
    get_config_path,
    get_project_root,
    inject_tool_paths,
    load_config,
    resolve_app_path,
    save_config,
)
from docscan.database import Database
from docscan.llm import LLMError, check_strata_connection
from docscan.ocr import check_ocr_environment
from docscan.pipeline import DocScanPipeline
from docscan.watcher import FolderWatcher


class ApproveRequest(BaseModel):
    doc_date: str = ""
    sender: str = ""
    document_type: str = ""
    subject: str = ""
    category: str = ""
    language: str = ""
    summary: str = ""


class PreviewPathRequest(BaseModel):
    doc_date: str = ""
    sender: str = ""
    document_type: str = ""
    subject: str = ""
    category: str = ""
    language: str = ""


class DismissRequest(BaseModel):
    delete_source: bool = False


def create_app(
    *,
    base_dir: Path | None = None,
    config_path: Path | None = None,
    start_watcher: bool = True,
) -> FastAPI:
    root = base_dir or get_project_root()
    cfg_path = config_path or get_config_path(root)
    cfg = load_config(cfg_path)
    inject_tool_paths(cfg)

    db_path = resolve_app_path(cfg.data_dir, base_dir=root) / "docscan.db"
    db = Database(db_path)
    pipeline = DocScanPipeline(cfg, db, base_dir=root)
    watcher = FolderWatcher(pipeline)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        pipeline.start()
        if start_watcher and pipeline.get_config().auto_watch:
            watcher.start()
            pipeline.scan_watch_folder()
        try:
            yield
        finally:
            watcher.stop()
            pipeline.stop()
            db.close()

    app = FastAPI(title="DocScan", version="0.1.0", lifespan=lifespan)
    app.state.db = db
    app.state.pipeline = pipeline
    app.state.watcher = watcher
    app.state.config_path = cfg_path
    app.state.base_dir = root

    @app.get("/api/health")
    def get_health() -> dict[str, Any]:
        current = pipeline.get_config()
        ocr_env = check_ocr_environment(current)
        strata = check_strata_connection(
            current.strata_host,
            current.strata_port,
            api_key=current.strata_api_key,
        )
        configured_model = (current.strata_model or "").strip()
        available_models = strata.get("models", [])
        if configured_model and configured_model.lower() != "auto":
            model_available = configured_model in available_models if available_models else bool(strata["ok"])
            effective_model = configured_model
        else:
            model_available = bool(strata["ok"] and available_models)
            effective_model = available_models[0] if available_models else "auto"

        return {
            "status": "ok",
            "watcher_running": watcher.is_running,
            "watch_dir": str(pipeline.watch_dir),
            "output_dir": str(pipeline.output_dir),
            "ocr": ocr_env,
            "strata": {
                **strata,
                "configured_model": configured_model,
                "effective_model": effective_model,
                "model_available": model_available,
            },
        }

    @app.get("/api/stats")
    def get_stats() -> dict[str, Any]:
        return {
            "counts": db.get_stats(),
            "watcher_running": watcher.is_running,
            "watch_dir": str(pipeline.watch_dir),
            "output_dir": str(pipeline.output_dir),
        }

    @app.get("/api/documents")
    def list_documents(
        status: str | None = Query(default=None),
        search: str | None = Query(default=None),
        category: str | None = Query(default=None),
        limit: int = Query(default=100, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, Any]:
        docs = db.list_documents(status=status, search=search, category=category, limit=limit, offset=offset)
        for d in docs:
            try:
                d["preview_dest_path"] = pipeline.preview_destination(d)
            except Exception:
                d["preview_dest_path"] = ""
        return {"documents": docs}

    @app.get("/api/documents/{doc_id}")
    def get_document(doc_id: str) -> dict[str, Any]:
        doc = db.get_document(doc_id)
        if not doc:
            raise HTTPException(status_code=404, detail="Document not found")
        try:
            doc["preview_dest_path"] = pipeline.preview_destination(doc)
        except Exception:
            doc["preview_dest_path"] = ""
        doc["events"] = db.list_events(document_id=doc_id, limit=30)
        return doc

    @app.get("/api/documents/{doc_id}/pdf")
    def get_document_pdf(doc_id: str) -> FileResponse:
        doc = db.get_document(doc_id)
        if not doc:
            raise HTTPException(status_code=404, detail="Document not found")
        candidates = [
            doc.get("staged_searchable_path"),
            doc.get("filed_path"),
            doc.get("staged_original_path"),
            doc.get("source_path"),
        ]
        for c in candidates:
            if c and Path(c).is_file():
                return FileResponse(
                    path=c,
                    media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{Path(c).name}"'},
                )
        raise HTTPException(status_code=404, detail="PDF file not available on disk")

    @app.post("/api/documents/upload")
    async def upload_document(file: UploadFile = File(...)) -> dict[str, Any]:
        filename = file.filename or "upload.pdf"
        if not filename.lower().endswith(".pdf"):
            raise HTTPException(status_code=400, detail="Only PDF files are supported.")
        content = await file.read()
        if not content:
            raise HTTPException(status_code=400, detail="Uploaded file is empty.")
        doc = pipeline.enqueue_uploaded_file(filename, content)
        return {"document": doc}

    @app.post("/api/documents/{doc_id}/approve")
    def approve_document(doc_id: str, payload: ApproveRequest) -> dict[str, Any]:
        try:
            doc = pipeline.approve_and_file(doc_id, payload.model_dump())
            return {"document": doc}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/documents/{doc_id}/rerun-llm")
    def rerun_llm(doc_id: str) -> dict[str, Any]:
        try:
            doc = pipeline.rerun_llm(doc_id)
            return {"document": doc}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except LLMError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.post("/api/documents/{doc_id}/retry")
    def retry_document(doc_id: str) -> dict[str, Any]:
        try:
            doc = pipeline.retry_document(doc_id)
            return {"document": doc}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/documents/{doc_id}/dismiss")
    def dismiss_document(doc_id: str, payload: DismissRequest) -> dict[str, Any]:
        try:
            doc = pipeline.dismiss_document(doc_id, delete_source=payload.delete_source)
            return {"document": doc}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/preview-path")
    def preview_path(payload: PreviewPathRequest) -> dict[str, str]:
        return {"destination_path": pipeline.preview_destination(payload.model_dump())}

    @app.post("/api/scan-now")
    def scan_now() -> dict[str, Any]:
        queued = pipeline.scan_watch_folder()
        return {"queued_count": len(queued), "documents": queued}

    @app.get("/api/events")
    def list_events(limit: int = Query(default=50, ge=1, le=200)) -> dict[str, Any]:
        return {"events": db.list_events(limit=limit)}

    @app.get("/api/config")
    def get_config() -> dict[str, Any]:
        return pipeline.get_config().model_dump()

    @app.put("/api/config")
    def update_config(new_cfg: AppConfig) -> dict[str, Any]:
        save_config(new_cfg, cfg_path)
        inject_tool_paths(new_cfg)
        pipeline.update_config(new_cfg)
        if start_watcher:
            watcher.reload(new_cfg.auto_watch)
        return new_cfg.model_dump()

    @app.get("/api/strata/test")
    def strata_test(
        host: str | None = Query(default=None),
        port: int | None = Query(default=None, ge=1, le=65535),
        api_key: str | None = Query(default=None),
    ) -> dict[str, Any]:
        current = pipeline.get_config()
        target_host = host if host is not None else current.strata_host
        target_port = port if port is not None else current.strata_port
        target_key = api_key if api_key is not None else current.strata_api_key
        return check_strata_connection(target_host, target_port, api_key=target_key)

    web_dir = get_project_root() / "web"
    if web_dir.is_dir():
        app.mount("/", StaticFiles(directory=str(web_dir), html=True), name="web")

    return app
