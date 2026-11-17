"""FastAPI web interface for the Markdown content layer."""

from __future__ import annotations

import os
import uuid
from dataclasses import asdict, replace
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote, urlparse

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from ..content.agents.runtime import AgentRuntime
from ..domain.auth import AuthStore, ROLES, sign_session, verify_session
from ..domain.logging import request_id_var
from ..content.graph import (
    NODE_KIND_LABELS,
    RELATION_LABELS,
    layout_graph,
)
from ..content.model import (
    CHANGE_TYPE_LABELS,
    CITATION_STATUS_LABELS,
    MEMBER_ROLE_LABELS,
    PERMISSION_LABELS,
    RECOMMENDATION_KIND_LABELS,
    REVIEW_MODE_LABELS,
    SEVERITY_LABELS,
    SOURCE_KIND_LABELS,
    STATUS_LABELS,
    SUPERVISION_MODE_LABELS,
    WORK_KIND_LABELS,
)
from ..content.parser import parse_markdown
from ..content.service import ContentProject, actor_fields
from ..content.docx_export import DocxTemplate
from ..content.export import build_project_zip
from ..content.sources import parse_source_list
from ..research import (
    ADVANTAGES,
    HYPOTHESES,
    NOVELTY,
    build_benchmark,
    build_compliance,
)
from ..research.novelty import TESTS_EVIDENCE

WEB_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = WEB_DIR / "templates"
STATIC_DIR = WEB_DIR / "static"


def _safe_next(value: str, fallback: str) -> str:
    """Only allow same-site navigation after a change decision."""
    if value.startswith("/changes") and not value.startswith("//"):
        return value
    return fallback


def _redirect_with_message(url: str, message: str) -> RedirectResponse:
    separator = "&" if "?" in url else "?"
    return RedirectResponse(f"{url}{separator}message={quote(message)}", status_code=303)


@lru_cache(maxsize=1)
def _science_data() -> dict[str, object]:
    """Build the deterministic demonstration bench once per process."""
    return {
        "benchmark": build_benchmark(),
        "compliance": build_compliance(),
    }


def create_app(
    root: str | Path,
    *,
    content_dir: str | None = None,
    db_path: str | Path | None = None,
    auth: bool | None = None,
    local_mode: bool | None = None,
) -> FastAPI:
    app = FastAPI(title="Контур: содержание работы", version="0.1.0")

    @app.middleware("http")
    async def request_id_middleware(request: Request, call_next):
        request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:12]
        token = request_id_var.set(request_id)
        try:
            response = await call_next(request)
        finally:
            request_id_var.reset(token)
        response.headers["X-Request-ID"] = request_id
        return response

    local_mode = os.environ.get("KONTUR_LOCAL", "0") == "1" if local_mode is None else local_mode
    project = ContentProject(root, content_dir=content_dir, db_path=db_path, local_mode=local_mode)
    app.state.project = project
    auth_enabled = False if local_mode else (os.environ.get("KONTUR_AUTH", "0") == "1" if auth is None else auth)
    auth_store = AuthStore(Path(root) / ".kontur" / "users.sqlite") if auth_enabled else None
    app.state.auth = auth_store
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    templates.env.filters["type_label"] = lambda value: CHANGE_TYPE_LABELS.get(value, value)
    templates.env.filters["severity_label"] = lambda value: SEVERITY_LABELS.get(value, value)
    templates.env.filters["status_label"] = lambda value: STATUS_LABELS.get(value, value)
    templates.env.filters["basename"] = lambda value: Path(value).name
    templates.env.filters["urlquote"] = lambda value: quote(str(value), safe="/")
    templates.env.filters["node_kind_label"] = lambda value: NODE_KIND_LABELS.get(value, value)
    templates.env.filters["relation_label"] = lambda value: RELATION_LABELS.get(value, value)
    templates.env.filters["work_kind_label"] = lambda value: WORK_KIND_LABELS.get(value, value)
    templates.env.filters["source_kind_label"] = lambda value: SOURCE_KIND_LABELS.get(value, value)
    templates.env.filters["citation_status_label"] = lambda value: CITATION_STATUS_LABELS.get(value, value)
    templates.env.filters["recommendation_kind_label"] = lambda value: RECOMMENDATION_KIND_LABELS.get(value, value)
    templates.env.filters["review_mode_label"] = lambda value: REVIEW_MODE_LABELS.get(value, value)
    templates.env.filters["supervision_mode_label"] = lambda value: SUPERVISION_MODE_LABELS.get(value, value)
    templates.env.filters["member_role_label"] = lambda value: MEMBER_ROLE_LABELS.get(value, value)
    templates.env.filters["permission_label"] = lambda value: PERMISSION_LABELS.get(value, value)

    def _actor(request: Request) -> dict[str, object]:
        user = getattr(request.state, "user", None)
        if user:
            return dict(user)
        return {"sub": 0, "login": "local", "role": "author"}

    def _require_admin(request: Request) -> dict[str, object]:
        actor = _actor(request)
        if actor.get("role") != "admin":
            raise HTTPException(status_code=403, detail="admin role required")
        return actor

    def render(request: Request, name: str, **context: object) -> HTMLResponse:
        actor = _actor(request)
        context.setdefault("stats", project.stats())
        context.setdefault("content_dir", project.content_dir)
        context.setdefault("works", project.list_works())
        context.setdefault("review_mode", project.config.review_mode)
        context.setdefault("mentor_name", project.config.mentor_name)
        context.setdefault("required_roles", project.required_roles())
        context.setdefault("message", request.query_params.get("message", ""))
        context.setdefault("current_user", actor)
        context.setdefault("is_admin", actor.get("role") == "admin")
        context.setdefault("auth_enabled", auth_store is not None)
        context.setdefault("local_mode", local_mode)
        return templates.TemplateResponse(request, name, context)

    def _safe_local(value: str, fallback: str = "/") -> str:
        parsed = urlparse(value or "")
        if not parsed.netloc and parsed.path.startswith("/") and not parsed.path.startswith("//"):
            return value
        return fallback

    if auth_store is not None:
        @app.middleware("http")
        async def auth_middleware(request: Request, call_next):
            path = request.url.path
            if path.startswith("/static") or path in ("/login", "/health"):
                return await call_next(request)
            token = request.cookies.get("kontur_session", "")
            payload = verify_session(token) if token else None
            if payload is None:
                if path.startswith("/api/"):
                    from fastapi.responses import JSONResponse

                    return JSONResponse({"detail": "authentication required"}, status_code=401)
                return RedirectResponse(f"/login?next={quote(path)}", status_code=303)
            request.state.user = payload
            return await call_next(request)

        @app.get("/login", response_class=HTMLResponse)
        def login_page(request: Request, next: str = "/"):
            return render(request, "login.html", next=next, error="")

        @app.post("/login", response_class=HTMLResponse)
        def login(
            request: Request,
            login: str = Form(...),
            password: str = Form(...),
            next: str = Form("/"),
        ):
            user = auth_store.verify(login, password)
            if user is None:
                return render(request, "login.html", next=next, error="Неверный логин или пароль")
            response = RedirectResponse(_safe_local(next), status_code=303)
            response.set_cookie("kontur_session", sign_session(user), httponly=True, samesite="lax")
            return response

        @app.get("/logout")
        def logout():
            response = RedirectResponse("/login", status_code=303)
            response.delete_cookie("kontur_session")
            return response

        def _admin(request: Request) -> dict[str, object]:
            user = getattr(request.state, "user", None) or {}
            if user.get("role") != "admin":
                raise HTTPException(status_code=403, detail="admin role required")
            return user

        @app.get("/admin/users", response_class=HTMLResponse)
        def admin_users(request: Request):
            _admin(request)
            return render(request, "admin_users.html", users=auth_store.list_users(), roles=ROLES)

        @app.post("/admin/users")
        def admin_create_user(
            request: Request,
            login: str = Form(...),
            password: str = Form(...),
            role: str = Form("author"),
            display_name: str = Form(""),
        ):
            _admin(request)
            try:
                auth_store.add_user(login, password, role=role, display_name=display_name)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            return RedirectResponse("/admin/users?message=Пользователь+создан", status_code=303)

        @app.post("/admin/users/{user_id}/delete")
        def admin_delete_user(request: Request, user_id: int):
            _admin(request)
            auth_store.delete_user(user_id)
            return RedirectResponse("/admin/users?message=Пользователь+удалён", status_code=303)

        @app.post("/admin/users/{user_id}/role")
        def admin_set_role(request: Request, user_id: int, role: str = Form(...)):
            _admin(request)
            auth_store.set_role(user_id, role)
            return RedirectResponse("/admin/users?message=Роль+изменена", status_code=303)

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        return render(
            request,
            "index.html",
            documents=project.list_documents(),
            pending=project.list_changes(status="pending", limit=10),
            impacts=project.list_impacts(status="open"),
            agent_messages=project.store.list_agent_messages(limit=6),
        )

    @app.get("/documents", response_class=HTMLResponse)
    def documents(request: Request):
        return render(
            request,
            "documents.html",
            documents=project.list_documents(),
            work_for=project.work_for,
        )

    @app.get("/works", response_class=HTMLResponse)
    def works(request: Request):
        return render(request, "works.html", works=project.list_works())

    @app.get("/works/new", response_class=HTMLResponse)
    def new_work(request: Request):
        return render(request, "work_new.html", title="", kind="group")

    @app.post("/works/new")
    def create_work(request: Request, title: str = Form(...), kind: str = Form("group")):
        try:
            work = project.create_work(title, kind, actor=_actor(request))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        key = quote(work.key, safe="")
        return RedirectResponse(
            f"/works/{key}?message=Работа+создана", status_code=303
        )

    @app.get("/works/{key:path}/history", response_class=HTMLResponse)
    def work_history(request: Request, key: str):
        if project.work_by_key(key) is None:
            raise HTTPException(status_code=404, detail="Работа не найдена")
        if not project.can_view_work(key, _actor(request)):
            raise HTTPException(status_code=403, detail="Нет доступа к работе")
        return render(
            request,
            "work_history.html",
            history=project.work_history(key),
            work=project.work_by_key(key),
        )

    @app.get("/works/{key:path}", response_class=HTMLResponse)
    def work(request: Request, key: str):
        item = project.work_by_key(key)
        if item is None:
            raise HTTPException(status_code=404, detail="Работа не найдена")
        if not project.can_view_work(key, _actor(request)):
            raise HTTPException(status_code=403, detail="Нет доступа к работе")
        documents_list = [
            project.get_document(path) for path in item.documents
        ]
        documents_list = [document for document in documents_list if document is not None]
        pending = [
            change
            for change in project.store.list_changes(status="pending", limit=300)
            if change.doc_path in set(item.documents)
        ]
        impacts = [
            impact
            for impact in project.list_impacts(status="open")
            if impact.source_path in set(item.documents)
            or impact.target_path in set(item.documents)
        ]
        return render(
            request,
            "work.html",
            work=item,
            documents=documents_list,
            pending=pending,
            impacts=impacts,
            source_count=len(project.list_sources(key)),
            settings=project.work_settings(key),
            members=project.work_members(key),
            can_manage=project.can_manage_work(key, _actor(request)),
            can_supervise=project.can_supervise(key, _actor(request)),
            users=auth_store.list_users() if auth_store is not None else [],
            mode_labels=SUPERVISION_MODE_LABELS,
            permission_labels=PERMISSION_LABELS,
            history=project.work_history(key),
        )

    @app.post("/works/{key:path}/supervisors")
    def add_supervisor(
        request: Request,
        key: str,
        user_id: int = Form(...),
        permissions: list[str] = Form(["comment"]),
    ):
        user = auth_store.get_user(user_id) if auth_store is not None else None
        if user is None:
            raise HTTPException(status_code=400, detail="Пользователь не найден")
        try:
            project.add_supervisor(
                key,
                user.id,
                user.login,
                permissions=tuple(permissions),
                actor=_actor(request),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        return RedirectResponse(
            f"/works/{quote(key, safe='/')}?message=" + quote("Смотрящий добавлен"),
            status_code=303,
        )

    @app.post("/works/{key:path}/supervisors/{user_id}/remove")
    def remove_supervisor(request: Request, key: str, user_id: int):
        try:
            project.remove_supervisor(key, user_id, actor=_actor(request))
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        return RedirectResponse(
            f"/works/{quote(key, safe='/')}?message=" + quote("Смотрящий удалён"),
            status_code=303,
        )

    @app.post("/works/{key:path}/supervision")
    def set_supervision(
        request: Request,
        key: str,
        mode: str = Form("solo"),
    ):
        try:
            project.set_supervision_mode(key, mode, actor=_actor(request))
        except (PermissionError, ValueError) as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        return RedirectResponse(
            f"/works/{quote(key, safe='/')}?message=" + quote("Режим надзора изменён"),
            status_code=303,
        )

    @app.get("/documents/new", response_class=HTMLResponse)
    def new_document(request: Request):
        work_key = request.query_params.get("work", "")
        work = project.work_by_key(work_key) if work_key else None
        initial_path = f"{work.key}/" if work is not None and work.kind == "group" else ""
        content = (
            f"# {work.title}\n\n"
            if work is not None and work.kind == "monolith"
            else "# Новый документ\n\n"
        )
        return render(
            request,
            "edit.html",
            path=initial_path,
            content=content,
            is_new=True,
            work=work,
        )

    @app.post("/documents/new")
    def create_document(
        request: Request,
        path: str = Form(...),
        content: str = Form(...),
    ):
        try:
            result = project.save_document(path.strip(), content, actor=_actor(request))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        target = f"/documents/{quote(result.document.path, safe='/')}"
        return RedirectResponse(target + "?message=Документ+создан", status_code=303)

    @app.get("/documents/{path:path}/edit", response_class=HTMLResponse)
    def edit_document(request: Request, path: str):
        document = project.get_document(path)
        if document is None:
            raise HTTPException(status_code=404, detail="Документ не найден")
        actor = _actor(request)
        if not project.can_edit_document(document.path, actor):
            raise HTTPException(status_code=403, detail="Редактирование недоступно")
        if not project.registry.editable(document.path):
            raise HTTPException(
                status_code=400,
                detail="Этот формат доступен только для чтения; редактируйте Markdown-версию",
            )
        return render(
            request,
            "edit.html",
            path=document.path,
            content=document.content,
            is_new=False,
            work=project.work_for(document.path),
            can_edit=True,
        )

    @app.post("/documents/{path:path}/edit")
    def save_document(request: Request, path: str, content: str = Form(...)):
        actor = _actor(request)
        if not project.can_edit_document(path, actor):
            raise HTTPException(status_code=403, detail="Редактирование недоступно")
        role = str(actor.get("role", "author"))
        try:
            result = project.save_document(
                path,
                content,
                actor=actor,
                publish=role in {"mentor", "admin"},
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if result.changes:
            target = "/changes?status=pending"
            message = f"Сохранено; кандидатов изменений: {len(result.changes)}"
        else:
            target = f"/documents/{quote(result.document.path, safe='/')}"
            message = "Сохранено; семантических изменений нет"
        return RedirectResponse(
            target + "?message=" + quote(message),
            status_code=303,
        )

    @app.get("/documents/{path:path}/download")
    def download_document(request: Request, path: str):
        item = project.get_document(path)
        if item is None:
            raise HTTPException(status_code=404, detail="Документ не найден")
        if not project.can_view_work(project.work_key_for(item.path), _actor(request)):
            raise HTTPException(status_code=403, detail="Нет доступа к документу")
        target = (project.content_root / item.path).resolve()
        root = project.content_root.resolve()
        if root not in target.parents and target != root:
            raise HTTPException(status_code=400, detail="Некорректный путь")
        if not target.is_file():
            raise HTTPException(status_code=404, detail="Файл не найден")
        return FileResponse(target, filename=target.name)

    @app.get("/documents/{path:path}/export", response_class=HTMLResponse)
    def export_document_page(request: Request, path: str):
        item = project.get_document(path)
        if item is None:
            raise HTTPException(status_code=404, detail="Документ не найден")
        if not project.can_view_work(project.work_key_for(item.path), _actor(request)):
            raise HTTPException(status_code=403, detail="Нет доступа к документу")
        templates_ = project.docx_templates()
        selected = request.query_params.get("template", "gost")
        return render(
            request,
            "export_docx.html",
            document=item,
            templates=templates_,
            selected=selected,
            author=(request.query_params.get("author") or _actor(request).get("login", "")),
        )

    @app.get("/documents/{path:path}/export.docx")
    def export_document_docx(request: Request, path: str, template: str = "gost", author: str = ""):
        item = project.get_document(path)
        if item is None:
            raise HTTPException(status_code=404, detail="Документ не найден")
        if not project.can_view_work(project.work_key_for(item.path), _actor(request)):
            raise HTTPException(status_code=403, detail="Нет доступа к документу")
        exported = project.export_document_docx(path, template_name=template, author=author)
        if exported is None:
            raise HTTPException(status_code=404, detail="Шаблон или документ не найден")
        data, used = exported
        filename = f"{Path(item.path).stem}.docx"
        encoded = quote(filename)
        return Response(
            content=data,
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            headers={"Content-Disposition": f"attachment; filename=\"document.docx\"; filename*=UTF-8''{encoded}"},
        )

    @app.post("/docx-templates")
    def save_docx_template(
        request: Request,
        name: str = Form(...),
        label: str = Form(""),
        font: str = Form("Times New Roman"),
        font_size: int = Form(14),
        heading_font: str = Form("Times New Roman"),
        line_spacing: float = Form(1.5),
        margin_top: float = Form(2.0),
        margin_right: float = Form(1.5),
        margin_bottom: float = Form(2.0),
        margin_left: float = Form(3.0),
        first_line_cm: float = Form(1.25),
        alignment: str = Form("both"),
        title_page: str = Form(""),
        toc: str = Form(""),
        path: str = Form(""),
    ):
        actor = _actor(request)
        if actor.get("role") not in {"admin", "mentor"}:
            raise HTTPException(status_code=403, detail="Настройка шаблонов доступна руководителю")
        clean = "".join(ch for ch in name.strip().lower().replace(" ", "-") if ch.isalnum() or ch in "-_")
        if not clean:
            raise HTTPException(status_code=400, detail="Некорректное имя шаблона")
        template = DocxTemplate(
            name=clean,
            label=label.strip() or clean,
            font=font.strip() or "Times New Roman",
            font_size=max(8, min(24, font_size)),
            heading_font=heading_font.strip() or font.strip() or "Times New Roman",
            line_spacing=max(1.0, min(3.0, line_spacing)),
            margins=(max(0.5, margin_top), max(0.5, margin_right), max(0.5, margin_bottom), max(0.5, margin_left)),
            first_line_cm=max(0.0, min(3.0, first_line_cm)),
            alignment=alignment if alignment in {"left", "right", "center", "both"} else "both",
            title_page=bool(title_page),
            toc=bool(toc),
        )
        project.save_docx_template(template)
        target = f"/documents/{quote(path)}/export?template={quote(clean)}" if path else "/"
        return RedirectResponse(target, status_code=303)

    @app.get("/documents/{path:path}/graph", response_class=HTMLResponse)
    def document_graph(request: Request, path: str):
        item = project.get_document(path)
        if item is None:
            raise HTTPException(status_code=404, detail="Документ не найден")
        graph = project.document_graph(path)
        if graph is None:
            raise HTTPException(status_code=404, detail="Документ не найден")
        layout = layout_graph(graph)
        positions = {
            entry.node.id: {"x": entry.x, "y": entry.y}
            for entry in layout.nodes
        }
        return render(
            request,
            "graph.html",
            document=item,
            graph=graph,
            layout=layout,
            positions=positions,
            graph_json=graph.to_dict(),
        )

    @app.get("/api/documents/{path:path}/graph")
    def document_graph_api(path: str):
        graph = project.document_graph(path)
        if graph is None:
            raise HTTPException(status_code=404, detail="Документ не найден")
        return graph.to_dict()

    @app.get("/sources", response_class=HTMLResponse)
    def sources(request: Request):
        work_key = request.query_params.get("work") or None
        work = project.work_by_key(work_key) if work_key else None
        if work_key and work is None:
            raise HTTPException(status_code=404, detail="Работа не найдена")
        return render(
            request,
            "sources.html",
            sources=project.list_sources(work.key) if work else [],
            selected_work=work.key if work else "",
            selected_work_obj=work,
            bibliography=project.bibliography_documents(work.key) if work else [],
            documents=project.list_documents(),
            source_counts={
                item.key: len(project.list_sources(item.key))
                for item in project.list_works()
            },
        )

    @app.post("/sources/autoparse")
    def autoparse_sources(work_key: str = Form(...)):
        work_key = work_key.strip()
        if not work_key:
            raise HTTPException(status_code=400, detail="Выберите работу")
        project.refresh_sources(work_key)
        count = len(project.list_sources(work_key))
        return RedirectResponse(
            f"/sources?work={quote(work_key)}&message="
            + quote(f"Автопарсер обновил источники: {count}"),
            status_code=303,
        )
    @app.post("/sources/new")
    def create_source(
        work_key: str = Form(...),
        number: int = Form(...),
        title: str = Form(...),
        authors: str = Form(""),
        year: str = Form(""),
        url: str = Form(""),
        doi: str = Form(""),
        note: str = Form(""),
        kind: str = Form("web"),
        doc_path: str = Form(""),
    ):
        try:
            project.add_source(
                work_key.strip(),
                int(number),
                title,
                authors=authors,
                year=year,
                url=url,
                doi=doi,
                note=note,
                kind=kind,
                doc_path=doc_path.strip(),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return RedirectResponse(
            f"/sources?work={quote(work_key.strip())}&message=" + quote("Источник добавлен"),
            status_code=303,
        )

    @app.post("/sources/bulk")
    def create_sources_bulk(
        work_key: str = Form(...),
        entries: str = Form(...),
        doc_path: str = Form(""),
    ):
        work_key = work_key.strip()
        if not work_key:
            raise HTTPException(status_code=400, detail="Выберите работу")
        drafts = parse_source_list(entries, work_key=work_key, doc_path=doc_path.strip())
        if not drafts:
            raise HTTPException(
                status_code=400,
                detail="Не найдено ни одной строки формата «[1] …» или «1. …»",
            )
        for draft in drafts:
            project.add_source(
                draft.work_key,
                draft.number,
                draft.title,
                authors=draft.authors,
                year=draft.year,
                url=draft.url,
                doi=draft.doi,
                note=draft.note,
                kind=draft.kind,
                doc_path=draft.doc_path,
            )
        return RedirectResponse(
            f"/sources?work={quote(work_key)}&message="
            + quote(f"Добавлено источников: {len(drafts)}"),
            status_code=303,
        )

    @app.post("/sources/{source_id}/delete")
    def delete_source(source_id: int):
        source = project.store.get_source(source_id)
        project.delete_source(source_id)
        return RedirectResponse(
            f"/sources?work={quote(source.work_key if source else '')}&message="
            + quote("Источник удалён"),
            status_code=303,
        )

    @app.post("/sources/copy")
    def copy_sources(
        source_ids: list[int] = Form([]),
        source_work: str = Form(...),
        target_work: str = Form(...),
    ):
        if not source_ids:
            raise HTTPException(status_code=400, detail="Выберите источники")
        if not target_work.strip():
            raise HTTPException(status_code=400, detail="Выберите работу-получателя")
        try:
            copied = project.copy_sources(source_ids, target_work.strip())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not copied:
            message = "Источники не выбраны"
        else:
            renumbered = [item for item in copied if item["old_number"] != item["new_number"]]
            message = f"Скопировано источников: {len(copied)}"
            if renumbered:
                message += "; часть номеров изменена из-за занятости"
        return RedirectResponse(
            f"/sources?work={quote(source_work.strip())}&message=" + quote(message),
            status_code=303,
        )

    @app.get("/settings", response_class=HTMLResponse)
    def settings(request: Request):
        return render(request, "settings.html", config=project.config)

    @app.post("/settings")
    def save_settings(
        review_mode: str = Form("author"),
        mentor_name: str = Form(""),
    ):
        if review_mode not in {"author", "mentor", "both"}:
            raise HTTPException(status_code=400, detail="Неизвестный режим подтверждения")
        project.save_config(
            replace(
                project.config,
                review_mode=review_mode,
                mentor_name=mentor_name.strip(),
            )
        )
        return RedirectResponse(
            "/settings?message=" + quote("Настройки сохранены"),
            status_code=303,
        )

    @app.get("/documents/{path:path}/versions", response_class=HTMLResponse)
    def document_versions(request: Request, path: str):
        item = project.get_document(path)
        if item is None:
            raise HTTPException(status_code=404, detail="Документ не найден")
        if not project.can_view_work(project.work_key_for(item.path), _actor(request)):
            raise HTTPException(status_code=403, detail="Нет доступа")
        return render(
            request,
            "versions.html",
            document=item,
            versions=project.document_versions(path),
            can_comment=project.can_comment(path, _actor(request)),
        )

    @app.get("/documents/{path:path}/versions/{version}", response_class=HTMLResponse)
    def document_version(request: Request, path: str, version: int):
        item = project.get_document(path)
        if item is None:
            raise HTTPException(status_code=404, detail="Документ не найден")
        if not project.can_view_work(project.work_key_for(item.path), _actor(request)):
            raise HTTPException(status_code=403, detail="Нет доступа")
        try:
            snapshot = project.document_version(path, version)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Версия не найдена") from exc
        return render(
            request,
            "version_detail.html",
            document=item,
            version=snapshot,
            rendered=project.registry.render(item.path, snapshot.content),
            comments=project.version_comments(path, version),
            can_comment=project.can_comment(path, _actor(request)),
        )

    @app.post("/documents/{path:path}/versions/{version}/comments")
    def add_version_comment(
        request: Request,
        path: str,
        version: int,
        body: str = Form(...),
        block_key: str = Form(""),
        anchor: str = Form(""),
    ):
        try:
            project.add_version_comment(
                path,
                version,
                body,
                block_key=block_key.strip() or None,
                anchor=anchor,
                actor=_actor(request),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return RedirectResponse(
            f"/documents/{quote(path, safe='/')}/versions/{version}?message="
            + quote("Комментарий добавлен"),
            status_code=303,
        )

    @app.post("/documents/{path:path}/versions/{version}/comments/{comment_id}/resolve")
    def resolve_version_comment(
        request: Request,
        path: str,
        version: int,
        comment_id: int,
    ):
        if not project.can_comment(path, _actor(request)):
            raise HTTPException(status_code=403, detail="Нет доступа")
        project.collab.resolve_comment(comment_id)
        return RedirectResponse(
            f"/documents/{quote(path, safe='/')}/versions/{version}?message="
            + quote("Комментарий закрыт"),
            status_code=303,
        )

    @app.get("/documents/{path:path}", response_class=HTMLResponse)
    def document(request: Request, path: str):
        item = project.get_document(path)
        if item is None:
            raise HTTPException(status_code=404, detail="Документ не найден")
        if not project.can_view_work(project.work_key_for(item.path), _actor(request)):
            raise HTTPException(status_code=403, detail="Нет доступа к документу")
        parsed = project.registry.parse(item.path, item.content)
        annotated = project.annotate_document(path)
        return render(
            request,
            "document.html",
            document=item,
            rendered=annotated["html"] if annotated else project.registry.render(item.path, item.content),
            outline=parsed.headings,
            changes=project.store.list_changes(doc_path=item.path, limit=50),
            recommendations=project.document_recommendations(path),
            citations=annotated["citations"] if annotated else (),
            missing_citations=annotated["missing"] if annotated else 0,
            can_edit=project.can_edit_document(path, _actor(request)),
            editable=project.registry.editable(path),
            versions=project.document_versions(path)[:5],
            open_comments=len(project.collab.comments(doc_path=path, status="open")),
        )

    @app.get("/changes", response_class=HTMLResponse)
    def changes(request: Request):
        status = request.query_params.get("status") or None
        doc_path = request.query_params.get("doc") or None
        changes_list = project.store.list_changes(
            status=status, doc_path=doc_path, limit=300
        )
        pending_tabs = project.store.list_changes(status="pending", limit=300)

        selected = None
        raw_selected = request.query_params.get("change")
        if raw_selected:
            try:
                selected = project.store.get_change(int(raw_selected))
            except ValueError:
                selected = None
        if selected is None and status in (None, "pending") and changes_list:
            selected = changes_list[0]

        impacts = (
            [
                impact
                for impact in project.list_impacts()
                if impact.change_id == selected.id
            ]
            if selected
            else []
        )
        next_url = "/changes?status=pending"
        if doc_path:
            next_url += f"&doc={quote(doc_path)}"

        return render(
            request,
            "changes.html",
            changes=changes_list,
            pending_tabs=pending_tabs,
            selected=selected,
            impacts=impacts,
            reviews=project.reviews_for(selected.id) if selected else (),
            next_url=next_url,
            required_roles=(
                project.required_roles(project.work_key_for(selected.doc_path))
                if selected
                else project.required_roles()
            ),
            status=status or "",
            doc_path=doc_path or "",
        )

    @app.get("/changes/{change_id}", response_class=HTMLResponse)
    def change(request: Request, change_id: int):
        item = project.store.get_change(change_id)
        if item is None:
            raise HTTPException(status_code=404, detail="Изменение не найдено")
        return render(
            request,
            "change.html",
            change=item,
            impacts=[
                impact
                for impact in project.list_impacts()
                if impact.change_id == change_id
            ],
            reviews=project.reviews_for(change_id),
            next_url="/changes?status=pending",
            required_roles=project.required_roles(project.work_key_for(item.doc_path)),
        )

    def _default_review_role(change: object | None = None) -> str:
        if change is not None:
            work_key = project.work_key_for(change.doc_path)
            roles = project.required_roles(work_key)
            if roles:
                return roles[0]
        return "mentor" if project.config.review_mode == "mentor" else "author"

    def _review(
        request: Request,
        change_id: int,
        role: str,
        decision: str,
        next_url: str,
    ) -> RedirectResponse:
        before = project.store.get_change(change_id)
        if before is None:
            raise HTTPException(status_code=404, detail="Изменение не найдено")
        try:
            change = project.review_change(
                change_id,
                role or _default_review_role(before),
                decision,
                actor=_actor(request),
            )
        except (ValueError, PermissionError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        target = _safe_next(next_url, "/changes?status=pending")
        if change.status == "rejected":
            message = "Изменение отклонено; текст возвращён"
        elif change.status == "confirmed":
            impacts = [
                impact
                for impact in project.list_impacts()
                if impact.change_id == change_id
            ]
            message = f"Подтверждено; создано воздействий: {len(impacts)}"
        else:
            required = set(project.required_roles(project.work_key_for(change.doc_path)))
            pending = required - {
                review.reviewer_role for review in project.reviews_for(change_id)
            }
            message = "Решение записано; ожидается: " + ", ".join(sorted(pending))
        return _redirect_with_message(target, message)

    @app.post("/changes/{change_id}/confirm")
    def confirm_change(
        request: Request,
        change_id: int,
        next: str = Form(""),
        role: str = Form(""),
    ):
        return _review(request, change_id, role, "approve", next)

    @app.post("/changes/{change_id}/reject")
    def reject_change(
        request: Request,
        change_id: int,
        next: str = Form(""),
        role: str = Form(""),
    ):
        return _review(request, change_id, role, "reject", next)

    @app.post("/changes/bulk")
    def bulk_change(
        request: Request,
        change_ids: list[int] = Form([]),
        decision: str = Form(...),
        role: str = Form(""),
        next: str = Form(""),
    ):
        target = _safe_next(next, "/changes?status=pending")
        ids = list(dict.fromkeys(change_ids))
        if not ids:
            return _redirect_with_message(target, "Не выбрано ни одного изменения")
        if decision not in {"approve", "reject"}:
            raise HTTPException(status_code=400, detail="Неизвестное решение")
        confirmed = rejected = pending = failed = 0
        for change_id in ids:
            before = project.store.get_change(change_id)
            if before is None:
                failed += 1
                continue
            reviewer = role or _default_review_role(before)
            try:
                item = project.review_change(
                    change_id,
                    reviewer,
                    decision,
                    actor=_actor(request),
                )
            except (KeyError, ValueError, PermissionError):
                failed += 1
                continue
            if item.status == "confirmed":
                confirmed += 1
            elif item.status == "rejected":
                rejected += 1
            else:
                pending += 1
        parts = []
        if confirmed:
            parts.append(f"подтверждено: {confirmed}")
        if rejected:
            parts.append(f"отклонено: {rejected}")
        if pending:
            parts.append(f"ожидает второго подтверждения: {pending}")
        if failed:
            parts.append(f"не удалось: {failed}")
        message = "Обработано " + (", ".join(parts) if parts else "0 изменений")
        return _redirect_with_message(target, message)

    @app.post("/changes/{change_id}/review")
    def review_change(
        request: Request,
        change_id: int,
        role: str = Form(...),
        decision: str = Form(...),
        next: str = Form(""),
    ):
        return _review(request, change_id, role, decision, next)

    @app.get("/impacts", response_class=HTMLResponse)
    def impacts(request: Request):
        status = request.query_params.get("status") or "open"
        items = project.list_impacts(status=None if status == "all" else status)
        return render(request, "impacts.html", impacts=items, status=status)

    @app.post("/impacts/{impact_id}/resolve")
    def resolve_impact(impact_id: int):
        try:
            project.resolve_impact(impact_id, "resolved")
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Воздействие не найдено") from exc
        return RedirectResponse("/impacts?message=Воздействие+закрыто", status_code=303)

    @app.post("/impacts/{impact_id}/dismiss")
    def dismiss_impact(impact_id: int):
        try:
            project.resolve_impact(impact_id, "dismissed")
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Воздействие не найдено") from exc
        return RedirectResponse("/impacts?message=Воздействие+отклонено", status_code=303)

    @app.get("/agents", response_class=HTMLResponse)
    def agents(request: Request):
        messages = project.store.list_agent_messages(limit=200)
        grouped: dict[str, list[object]] = {}
        for item in messages:
            grouped.setdefault(item.run_id, []).append(item)
        runs = [
            {
                "run_id": run_id,
                "created_at": items[0].created_at,
                "messages": list(reversed(items)),
            }
            for run_id, items in grouped.items()
        ]
        return render(request, "agents.html", runs=runs, messages=messages)

    @app.post("/agents/run")
    def run_agents():
        result = AgentRuntime(project).run()
        return RedirectResponse(
            f"/agents?message={quote('Агенты выполнили цикл: ' + result.run_id)}",
            status_code=303,
        )

    @app.post("/scan")
    def scan():
        result = project.scan()
        message = (
            f"Проиндексировано: {result.indexed}; обновлено: {result.updated}; "
            f"без изменений: {result.unchanged}; кандидатов: {len(result.changes)}"
        )
        return RedirectResponse("/?message=" + quote(message), status_code=303)

    @app.get("/admin/corpus", response_class=HTMLResponse)
    def admin_corpus(request: Request):
        _require_admin(request)
        return render(
            request,
            "admin_corpus.html",
            stats=project.stats(),
            works=project.list_works(),
            documents=project.list_documents(),
            members=project.collab.members,
            recent_events=project.collab.events(limit=100),
            recent_versions=[
                version
                for document in project.list_documents()
                for version in project.document_versions(document.path)[:3]
            ][:100],
        )

    @app.get("/admin/corpus/export")
    def admin_corpus_export(request: Request):
        _require_admin(request)
        data = build_project_zip(project.root)
        return Response(
            content=data,
            media_type="application/zip",
            headers={"Content-Disposition": 'attachment; filename="kontur-corpus.zip"'},
        )

    def _render_science(request: Request, section: str) -> HTMLResponse:
        _require_admin(request)
        data = _science_data()
        return render(
            request,
            "science.html",
            section=section,
            novelty=NOVELTY,
            hypotheses=HYPOTHESES,
            advantages=ADVANTAGES,
            benchmark=data["benchmark"],
            compliance=data["compliance"],
            tests=TESTS_EVIDENCE,
        )

    @app.get("/science", response_class=HTMLResponse)
    def science(request: Request):
        return _render_science(request, "overview")

    @app.get("/science/novelty", response_class=HTMLResponse)
    def science_novelty(request: Request):
        return _render_science(request, "novelty")

    @app.get("/science/comparison", response_class=HTMLResponse)
    def science_comparison(request: Request):
        return _render_science(request, "comparison")

    @app.get("/science/evidence", response_class=HTMLResponse)
    def science_evidence(request: Request):
        return _render_science(request, "evidence")

    @app.get("/science/compliance", response_class=HTMLResponse)
    def science_compliance(request: Request):
        return _render_science(request, "compliance")

    @app.get("/api/science")
    def api_science(request: Request):
        _require_admin(request)
        data = _science_data()
        return {
            "novelty": [asdict(card) for card in NOVELTY],
            "hypotheses": [asdict(card) for card in HYPOTHESES],
            "advantages": [asdict(row) for row in ADVANTAGES],
            "benchmark": data["benchmark"],
            "compliance": data["compliance"],
            "tests": TESTS_EVIDENCE,
        }

    @app.get("/health")
    def health():
        return {"status": "ok", "documents": project.store.count_documents()}

    return app
