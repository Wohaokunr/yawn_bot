# ruff: noqa: TID252, E501
"""Agent 群人设和人设库接口。"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Header, HTTPException, status
from nonebot_plugin_orm import get_session
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from ..data_models.group_agent_config import GroupAgentConfig
from ..yawn_agent.private import persona as private_persona
from ..yawn_agent.prompts.persona import (
    PersonaCard,
    apply_persona_card,
    persona_override_reason,
    persona_preview,
    reset_persona,
)
from ..yawn_agent.prompts.persona_library import (
    PersonaLibraryError,
    check_template_version,
    create_template,
    delete_template,
    get_template,
    list_templates,
    refresh_global_persona,
    serialize_template,
    template_card,
    update_template,
)
from .config import API_PATH
from .deps import (
    AdminOrManagerReadSession,
    AdminWriteSession,
    GroupAgentReadSession,
    GroupAgentWriteSession,
    ok,
)
from .hub import hub
from .manager_audit import note_manager_change
from .route_helpers import check_version, optimistic_write_lock, require_group
from .route_models import (
    PersonaApplyTemplateBody,
    PersonaPatch,
    PersonaTemplateCreateBody,
    PersonaTemplatePatchBody,
)
from .service import (
    persona_content_version,
    serialize_persona,
)

router = APIRouter(prefix=API_PATH)


def _new_config(group_id: int) -> GroupAgentConfig:
    # 列默认值只在 INSERT 时生效；新建行显式给出人设字段初值，
    # 否则 persona_version 为 None，``+= 1`` 会直接 500。
    return GroupAgentConfig(
        group_id=group_id,
        persona_enabled=False,
        persona_version=1,
        persona_profile={},
    )


def _require_safe_card(card: PersonaCard) -> None:
    reason = persona_override_reason(card)
    if reason is not None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"{reason}；人设只描述角色，系统规则不能被人设覆盖",
        )


def _library_http_error(exc: PersonaLibraryError) -> HTTPException:
    return HTTPException(exc.status, str(exc))


async def _save_group_card(
    group_id: int,
    body: PersonaPatch | PersonaApplyTemplateBody,
    session: GroupAgentWriteSession,
) -> dict[str, Any]:
    changed = False
    async with optimistic_write_lock, get_session() as db:
        await require_group(db, group_id)
        row = await db.get(GroupAgentConfig, group_id)
        check_version(row, body.version, version_of=persona_content_version)
        if isinstance(body, PersonaApplyTemplateBody):
            try:
                template = await get_template(db, body.template_id)
                check_template_version(template, body.template_version)
            except PersonaLibraryError as exc:
                raise _library_http_error(exc) from exc
            card, enabled = template_card(template), True
            detail = f"套用人设库：{template.name}"
        else:
            card, enabled = body.card, body.enabled
            detail = f"{'本群自定义' if enabled else '跟随全局'}：{card.name}"
        _require_safe_card(card)
        if row is None:
            row = _new_config(group_id)
            db.add(row)
        mutation = apply_persona_card(row, card, enabled=enabled)
        if mutation.semantic_changed:
            row.persona_version = int(row.persona_version or 1) + 1
            changed = True
        if mutation.storage_changed:
            await db.commit()
            await db.refresh(row)
        result = serialize_persona(row, group_id)
    if changed:
        await hub.notify_change("agent_persona", str(group_id), group_id=group_id)
    note_manager_change(session, group_id, "agent_persona", detail=detail)
    return ok(result)


@router.get("/agent/groups/{group_id}/persona")
async def get_agent_persona(
    group_id: int, _session: GroupAgentReadSession
) -> dict[str, Any]:
    async with get_session() as db:
        await require_group(db, group_id)
        row = await db.get(GroupAgentConfig, group_id)
        return ok(serialize_persona(row, group_id))


@router.put("/agent/groups/{group_id}/persona")
async def put_agent_persona(
    group_id: int, body: PersonaPatch, session: GroupAgentWriteSession
) -> dict[str, Any]:
    return await _save_group_card(group_id, body, session)


@router.post("/agent/persona-library/preview")
async def preview_agent_persona(
    card: PersonaCard, _session: AdminOrManagerReadSession,
) -> dict[str, Any]:
    return ok(persona_preview(card))


@router.post("/agent/groups/{group_id}/persona/apply-template")
async def apply_agent_persona_template(
    group_id: int, body: PersonaApplyTemplateBody, session: GroupAgentWriteSession
) -> dict[str, Any]:
    """复制人设库里的一张卡到本群，并切换为本群自定义。"""

    return await _save_group_card(group_id, body, session)


@router.delete("/agent/groups/{group_id}/persona")
async def reset_agent_persona(
    group_id: int,
    session: GroupAgentWriteSession,
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
) -> dict[str, Any]:
    changed = False
    async with optimistic_write_lock, get_session() as db:
        await require_group(db, group_id)
        row = await db.get(GroupAgentConfig, group_id)
        check_version(row, if_match, version_of=persona_content_version)
        if row is None:
            row = _new_config(group_id)
            db.add(row)
        mutation = reset_persona(row)
        if mutation.semantic_changed:
            row.persona_version = int(row.persona_version or 1) + 1
            changed = True
        if mutation.storage_changed:
            await db.commit()
            await db.refresh(row)
        result = serialize_persona(row, group_id)
    if changed:
        note_manager_change(session, group_id, "agent_persona", detail="恢复默认人设")
        await hub.notify_change("agent_persona", str(group_id), group_id=group_id)
    return ok(result)


# ---------------------------------------------------------------- 人设库


async def _library_changed(*, global_changed: bool) -> None:
    await hub.notify_change(
        "agent_persona_library", "global" if global_changed else None
    )
    await hub.notify_change("private_agent_persona", "library")


@router.get("/agent/persona-library")
async def list_persona_library(_session: AdminOrManagerReadSession) -> dict[str, Any]:
    async with get_session() as db:
        try:
            rows = await list_templates(db)
        except SQLAlchemyError as exc:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "人设库表不可用，请先执行数据库迁移（nb orm upgrade）",
            ) from exc
        if _session.role != "admin":
            return ok([serialize_template(row) for row in rows])
        usage = private_persona.template_usage()
        default = private_persona.load_policy().default_template_id
        return ok(
            [
                {
                    **serialize_template(row),
                    "privateUsers": usage.get(str(row.id), 0),
                    "isPrivateDefault": row.id == default,
                }
                for row in rows
            ]
        )


@router.post("/agent/persona-library")
async def create_persona_library_item(
    body: PersonaTemplateCreateBody, _session: AdminWriteSession
) -> dict[str, Any]:
    _require_safe_card(body.card)
    async with optimistic_write_lock, get_session() as db:
        try:
            row = await create_template(
                db, name=body.name, card=body.card, is_global=body.is_global
            )
        except PersonaLibraryError as exc:
            raise _library_http_error(exc) from exc
        except IntegrityError as exc:
            raise HTTPException(
                status.HTTP_409_CONFLICT, "人设库里已经有同名人设了"
            ) from exc
        await db.commit()
        await db.refresh(row)
        result = serialize_template(row)
        await refresh_global_persona(db)
    await _library_changed(global_changed=body.is_global)
    return ok(result)


@router.patch("/agent/persona-library/{template_id}")
async def patch_persona_library_item(
    template_id: int, body: PersonaTemplatePatchBody, _session: AdminWriteSession
) -> dict[str, Any]:
    if body.card is not None:
        _require_safe_card(body.card)
    async with optimistic_write_lock, get_session() as db:
        try:
            before = await get_template(db, template_id)
            was_global = bool(before.is_global)
            row = await update_template(
                db,
                template_id,
                version=body.version,
                name=body.name,
                card=body.card,
                is_global=body.is_global,
            )
        except PersonaLibraryError as exc:
            raise _library_http_error(exc) from exc
        except IntegrityError as exc:
            raise HTTPException(
                status.HTTP_409_CONFLICT, "人设库里已经有同名人设了"
            ) from exc
        await db.commit()
        await db.refresh(row)
        result = serialize_template(row)
        global_changed = was_global or bool(row.is_global)
        await refresh_global_persona(db)
    await _library_changed(global_changed=global_changed)
    return ok(result)


@router.delete("/agent/persona-library/{template_id}")
async def delete_persona_library_item(
    template_id: int,
    _session: AdminWriteSession,
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
) -> dict[str, Any]:
    async with optimistic_write_lock, get_session() as db:
        try:
            was_global = await delete_template(db, template_id, version=if_match)
        except PersonaLibraryError as exc:
            raise _library_http_error(exc) from exc
        await db.commit()
        await refresh_global_persona(db)
        if private_persona.load_policy().default_template_id == template_id:
            private_persona.save_policy(
                {"defaultTemplateId": None}, actor=_session.actor_fingerprint
            )
    await _library_changed(global_changed=was_global)
    return ok(
        {
            "id": str(template_id),
            "deleted": True,
            "wasGlobal": was_global,
            # 跟随这张模板的私聊用户会回退到私聊默认人设（不会报错）。
            "privateUsersAffected": private_persona.template_usage().get(str(template_id), 0),
        }
    )
