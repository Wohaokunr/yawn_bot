from __future__ import annotations

import importlib
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import nonebot
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()
if nonebot.get_plugin("yawn_core") is None:
    nonebot.load_from_toml("pyproject.toml")

auth = importlib.import_module("src.plugins.yawn_core.webui.auth")
app_module = importlib.import_module("src.plugins.yawn_core.webui.app")
environment_routes = importlib.import_module(
    "src.plugins.yawn_core.webui.environment_routes"
)
environment = importlib.import_module("src.plugins.yawn_core.webui.environment")
GROUP_RW_MODE = 0o660


@pytest.fixture
def env_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    env_path = tmp_path / ".env"
    example_path = tmp_path / ".env.example"
    example_path.write_text(
        """# ── AI 配置 ──────────
# 默认模型
AI_MODEL=default-model
# 默认提供商地址
AI_BASE_URL=https://default.test/v1
# API 密钥
AI_API_KEY=
# 自定义提供商
# AI_PROVIDERS=[]
# AI_PROXY_PROVIDERS=[]
# 自定义提供商密钥
# AI_PROVIDER_API_KEYS={}
# 默认档位提供商
AI_DEFAULT_PROVIDER=default
# 轻量档位提供商
AI_LIGHT_PROVIDER=default
# 识图档位提供商
AI_VISION_PROVIDER=default
# 轻量模型推理
AI_LIGHT_THINKING=disabled
# 默认模型图片能力
AI_DEFAULT_MULTIMODAL=auto
# 主动任务模型
AGENT_PROACTIVE_LLM_PROFILE=light
# 主动任务思考
AGENT_PROACTIVE_THINKING=inherit

# prose with lower_case=value is not a setting
""",
        encoding="utf-8",
    )
    env_path.write_text(
        "# keep this comment\n"
        "ENVIRONMENT=prod\n"
        "AI_MODEL=root-model\n"
        "AI_API_KEY=secret-value\n"
        "CUSTOM_FLAG=true\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(environment, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(environment, "ENV_PATH", env_path)
    monkeypatch.setattr(environment, "EXAMPLE_PATH", example_path)
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.delenv("AI_MODEL", raising=False)
    monkeypatch.delenv("YAWNBOT_DOTENV_KEYS", raising=False)
    return env_path, example_path


def test_environment_catalog_is_complete_and_secrets_are_masked(
    env_files: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    env_path, _example_path = env_files
    (env_path.parent / ".env.prod").write_text(
        "AI_MODEL=prod-model\n", encoding="utf-8"
    )
    snapshot = environment.load_environment()
    entries = {item["key"]: item for item in snapshot["entries"]}

    assert {
        "AI_MODEL",
        "AI_API_KEY",
        "AI_LIGHT_THINKING",
        "AI_DEFAULT_MULTIMODAL",
        "AGENT_PROACTIVE_LLM_PROFILE",
        "AGENT_PROACTIVE_THINKING",
        "CUSTOM_FLAG",
    } <= entries.keys()
    assert "lower_case" not in entries
    assert entries["CUSTOM_FLAG"]["section"] == "自定义配置"
    assert entries["AI_API_KEY"]["value"] is None
    assert "secret-value" not in str(snapshot)
    assert entries["AI_MODEL"]["value"] == "root-model"
    assert entries["AI_MODEL"]["source"] == "environment"
    assert entries["AI_MODEL"]["overridden"] is True
    assert snapshot["llmProviders"] == [
        {
            "id": "default",
            "baseUrl": "https://token-plan-cn.xiaomimimo.com/v1",
            "builtIn": True,
            "proxyPool": False,
            "apiKeyConfigured": True,
            "apiKeyRootConfigured": True,
            "baseUrlSource": "default",
            "apiKeySource": "env",
            "overridden": False,
        }
    ]
    assert "secret-value" not in str(snapshot["llmProviders"])

    monkeypatch.setenv("AI_MODEL", "process-model")
    overridden = environment.load_environment()
    model = next(item for item in overridden["entries"] if item["key"] == "AI_MODEL")
    assert model["source"] == "process"
    assert "process-model" not in str(overridden)

    # 入口脚本从受管配置文件注入的键属于面板自己的配置，不算外部覆盖
    monkeypatch.setenv("YAWNBOT_DOTENV_KEYS", "AI_MODEL,AI_API_KEY")
    managed = environment.load_environment()
    model = next(item for item in managed["entries"] if item["key"] == "AI_MODEL")
    assert model["source"] == "environment"
    (env_files[0].parent / ".env.prod").unlink(missing_ok=True)
    managed = environment.load_environment()
    model = next(item for item in managed["entries"] if item["key"] == "AI_MODEL")
    assert model["source"] == "env"
    assert model["overridden"] is False


def test_environment_update_through_symlink_keeps_link_and_mode(
    env_files: tuple[Path, Path],
) -> None:
    env_path, _example_path = env_files
    config_dir = env_path.parent / "config"
    config_dir.mkdir()
    managed = config_dir / ".env"
    managed.write_bytes(env_path.read_bytes())
    managed.chmod(0o660)
    env_path.unlink()
    env_path.symlink_to(Path("config") / ".env")

    version = environment.load_environment()["version"]
    environment.update_environment(version, [("AI_MODEL", "linked-model")])

    assert env_path.is_symlink()
    assert managed.stat().st_mode & 0o777 == GROUP_RW_MODE
    assert 'AI_MODEL="linked-model"' in managed.read_text(encoding="utf-8")
    assert not list(config_dir.glob(".env.*.tmp"))


def test_environment_update_preserves_comments_and_round_trips_values(
    env_files: tuple[Path, Path],
) -> None:
    env_path, _example_path = env_files
    version = environment.load_environment()["version"]
    result = environment.update_environment(
        version,
        [
            ("AI_MODEL", 'model with spaces and "quotes"'),
            ("AI_API_KEY", None),
            ("AGENT_PROACTIVE_LLM_PROFILE", "vision"),
            ("AGENT_PROACTIVE_THINKING", "disabled"),
        ],
    )

    content = env_path.read_text(encoding="utf-8")
    assert "# keep this comment" in content
    assert "AI_API_KEY=" not in content
    assert result["restartRequired"] is True
    snapshot = environment.load_environment()
    entries = {item["key"]: item for item in snapshot["entries"]}
    assert entries["AI_MODEL"]["value"] == 'model with spaces and "quotes"'
    assert entries["AGENT_PROACTIVE_LLM_PROFILE"]["value"] == "vision"
    assert entries["AGENT_PROACTIVE_THINKING"]["value"] == "disabled"

    with pytest.raises(environment.EnvironmentConflictError):
        environment.update_environment(version, [("AI_MODEL", "stale")])
    with pytest.raises(environment.EnvironmentValidationError):
        environment.update_environment(
            result["version"], [("AGENT_PROACTIVE_THINKING", "sometimes")]
        )


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("AI_LIGHT_THINKING", "inherit"),
        ("AI_DEFAULT_MULTIMODAL", "yes"),
        ("AGENT_PROACTIVE_LLM_PROFILE", "cheap"),
    ],
)
def test_environment_rejects_invalid_llm_enums(
    env_files: tuple[Path, Path], key: str, value: str
) -> None:
    _ = env_files
    version = environment.load_environment()["version"]
    with pytest.raises(environment.EnvironmentValidationError):
        environment.update_environment(version, [(key, value)])


def test_environment_round_trips_named_providers_without_exposing_keys(
    env_files: tuple[Path, Path],
) -> None:
    env_path, _example_path = env_files
    version = environment.load_environment()["version"]
    result = environment.update_environment(
        version,
        [
            ("AI_LIGHT_MODEL", "fast-model"),
            ("AI_LIGHT_PROVIDER", "fast"),
        ],
        [
            {"id": "default", "baseUrl": "https://default.test/v1"},
            {
                "id": "fast",
                "baseUrl": "https://fast.test/v1/",
                "apiKey": "fast-secret",
                "proxyPool": True,
            },
        ],
    )

    content = env_path.read_text(encoding="utf-8")
    assert "AI_PROVIDERS=" in content
    assert "AI_PROVIDER_API_KEYS=" in content
    snapshot = environment.load_environment()
    assert [item["id"] for item in snapshot["llmProviders"]] == ["default", "fast"]
    assert snapshot["llmProviders"][1]["baseUrl"] == "https://fast.test/v1"
    assert snapshot["llmProviders"][1]["apiKeyConfigured"] is True
    assert snapshot["llmProviders"][1]["proxyPool"] is True
    assert snapshot["llmProviders"][0]["proxyPool"] is False
    assert "fast-secret" not in str(snapshot)

    preserved = environment.update_environment(
        result["version"],
        [],
        [
            {"id": "default", "baseUrl": "https://default.test/v1"},
            {"id": "fast", "baseUrl": "https://fast-v2.test/v1"},
        ],
    )
    assert "fast-secret" in env_path.read_text(encoding="utf-8")

    with pytest.raises(
        environment.EnvironmentValidationError, match="引用了未知提供商"
    ):
        environment.update_environment(
            preserved["version"],
            [],
            [{"id": "default", "baseUrl": "https://default.test/v1"}],
        )


def test_environment_routes_require_csrf_and_report_conflicts(
    env_files: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = env_files
    monkeypatch.setattr(auth.config, "webui_admin_token", SecretStr("x" * 40))
    monkeypatch.setattr(auth.config, "webui_session_ttl_hours", 12)
    monkeypatch.setattr(auth.config, "webui_cookie_secure", False)
    auth.reset_login_failures_for_tests()
    app = FastAPI()
    app_module.register(app, include_spa=False)
    client = TestClient(app)
    login = client.post("/webui/api/v1/auth/login", json={"token": "x" * 40})
    csrf = login.json()["data"]["csrfToken"]
    response = client.get("/webui/api/v1/environment")
    assert response.status_code == 200, response.text  # noqa: PLR2004
    snapshot = response.json()["data"]

    tested: dict[str, object] = {}

    async def fake_test_connection(**kwargs: object) -> float:
        tested.update(kwargs)
        return 12.5

    monkeypatch.setattr(environment_routes, "test_llm_connection", fake_test_connection)
    connection = client.post(
        "/webui/api/v1/llm/test",
        headers={"X-CSRF-Token": csrf},
        json={
            "providerId": "default",
            "baseUrl": "https://draft.test/v1",
            "model": "draft-model",
            "proxyPool": True,
        },
    )
    assert connection.status_code == 200, connection.text  # noqa: PLR2004
    assert connection.json()["data"] == {"success": True, "latencyMs": 12.5}
    assert tested == {
        "base_url": "https://draft.test/v1",
        "api_key": "secret-value",
        "model": "draft-model",
        "proxy_pool": True,
        "api": "chat",
        "timeout": 10.0,
    }
    assert "secret-value" not in connection.text

    async def failing_test_connection(**_kwargs: object) -> float:
        raise RuntimeError("upstream rejected secret-value")  # noqa: TRY003

    monkeypatch.setattr(
        environment_routes, "test_llm_connection", failing_test_connection
    )
    failed_connection = client.post(
        "/webui/api/v1/llm/test",
        headers={"X-CSRF-Token": csrf},
        json={"providerId": "default", "model": "draft-model"},
    )
    assert failed_connection.status_code == 502  # noqa: PLR2004
    assert "secret-value" not in failed_connection.text
    assert "[REDACTED]" in failed_connection.text

    rejected = client.patch(
        "/webui/api/v1/environment",
        json={
            "version": snapshot["version"],
            "changes": [{"key": "AI_MODEL", "value": "next"}],
        },
    )
    assert rejected.status_code == 403  # noqa: PLR2004

    invalid = client.patch(
        "/webui/api/v1/environment",
        headers={"X-CSRF-Token": csrf},
        json={
            "version": snapshot["version"],
            "changes": [
                {"key": "AGENT_PROACTIVE_LLM_PROFILE", "value": "cheap"}
            ],
        },
    )
    assert invalid.status_code == 422  # noqa: PLR2004

    changed = client.patch(
        "/webui/api/v1/environment",
        headers={"X-CSRF-Token": csrf},
        json={
            "version": snapshot["version"],
            "changes": [{"key": "AI_API_KEY", "value": "new-secret"}],
        },
    )
    assert changed.status_code == 200  # noqa: PLR2004
    assert "new-secret" not in changed.text
    assert changed.json()["data"]["restartRequired"] is True

    conflict = client.patch(
        "/webui/api/v1/environment",
        headers={"X-CSRF-Token": csrf},
        json={
            "version": snapshot["version"],
            "changes": [{"key": "AI_MODEL", "value": "stale"}],
        },
    )
    assert conflict.status_code == 409  # noqa: PLR2004


def test_bundled_catalog_lists_every_plugin_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """配置目录不能再因精简 .env.example 而丢项；各插件 Config 字段都要登记。"""

    monkeypatch.setattr(environment, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(environment, "ENV_PATH", tmp_path / ".env")
    monkeypatch.setattr(environment, "EXAMPLE_PATH", tmp_path / ".env.example")
    snapshot = environment.load_environment()
    entries = {item["key"]: item for item in snapshot["entries"]}

    config_modules = {
        "src.yawn_telegram_adapter": ("TelegramConfig",),
        "src.plugins.yawn_core.llm": ("AIChatConfig",),
        "src.plugins.yawn_core.private_chat_bridge": ("PrivateAgentConfig",),
        "src.plugins.yawn_core.webui.config": ("WebUIConfig",),
        "src.plugins.yawn_core.yawn_agent.prompts.persona": ("AgentPersonaDefaults",),
        "src.plugins.yawn_core.yawn_fanqie.config": ("Config",),
        "src.plugins.yawn_core.yawn_rpg.config": ("Config",),
        "src.plugins.yawn_core.yawn_werewolf.config": ("Config",),
    }
    expected: set[str] = set()
    for module_name, class_names in config_modules.items():
        module = importlib.import_module(module_name)
        for class_name in class_names:
            expected.update(
                name.upper() for name in getattr(module, class_name).model_fields
            )
    assert expected - entries.keys() == set()
    assert "自定义配置" not in {item["section"] for item in entries.values()}

    for key in ("RPG_KP_MAX_TOKENS", "AI_MAX_TOKENS", "WEBUI_COOKIE_SECURE"):
        assert entries[key]["secret"] is False
    for key in (
        "AI_API_KEY",
        "AI_PROVIDER_API_KEYS",
        "AI_PROXY_URL",
        "WEBUI_ADMIN_TOKEN",
        "ONEBOT_V11_ACCESS_TOKEN",
        "SENTRY_DSN",
        "FANQIE_THIRD_PARTY_FALLBACK_TOKEN",
    ):
        assert entries[key]["secret"] is True
    assert entries["RPG_KP_MAX_TOKENS"]["kind"] == "integer"
    assert entries["WW_AI_ENABLED"]["kind"] == "boolean"


def test_telegram_tokens_are_masked_in_environment_snapshot(
    env_files: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    env_path, _ = env_files
    env_path.write_text(
        "TELEGRAM_BOT_TOKEN=123:synthetic-single\n"
        'TELEGRAM_BOTS=[{"token":"234:synthetic-list"}]\n'
        "TELEGRAM_PROXY=http://proxy-user:synthetic-proxy@localhost:8765\n"
        "YAWN_TELEGRAM_PRIVATE_PILOT_ENROLLMENT=12:955:-10010\n",
        encoding="utf-8",
    )
    for key in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_BOTS", "TELEGRAM_PROXY"):
        monkeypatch.delenv(key, raising=False)
    snapshot = environment.load_environment()
    entries = {item["key"]: item for item in snapshot["entries"]}
    for key in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_BOTS", "TELEGRAM_PROXY"):
        assert entries[key]["secret"]
        assert entries[key]["value"] is None
        assert entries[key]["defaultValue"] is None
    assert "synthetic-single" not in str(snapshot)
    assert "synthetic-list" not in str(snapshot)
    assert "synthetic-proxy" not in str(snapshot)
    assert "12:955:-10010" not in str(snapshot)


@pytest.fixture
def telegram_editor(
    env_files: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> tuple[TestClient, Path]:
    # Config, users and network endpoints are entirely synthetic.
    path, _ = env_files
    path.write_text(
        "# keep unrelated settings\nDRIVER=~fastapi+~httpx\nTELEGRAM_BOTS=[]\n"
        "TELEGRAM_BOT_TOKEN=123:old-fake\nTELEGRAM_PROXY=http://old-fake.invalid\n",
        encoding="utf-8",
    )
    for key in (
        "DRIVER",
        "PROXY",
        "TELEGRAM_BOT_MODE",
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_BOTS",
        "TELEGRAM_PROXY",
        "TELEGRAM_WEBHOOK_URL",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(auth.config, "webui_admin_token", SecretStr("x" * 40))
    app = FastAPI()
    app_module.register(app, include_spa=False)
    return TestClient(app), path


_TG_SETTINGS = "/webui/api/v1/telegram-settings"


def _admin_csrf(client: TestClient) -> dict[str, str]:
    cookie, session = auth.create_session()
    client.cookies.set(auth.COOKIE_NAME, cookie)
    return {"X-CSRF-Token": session.csrf_token}


@pytest.mark.parametrize(
    ("role", "status"), [(None, 401), ("guest", 403), ("user", 403)]
)
def test_telegram_editor_permissions(
    telegram_editor: tuple[TestClient, Path], role: str | None, status: int
) -> None:
    client, path = telegram_editor
    before = path.read_bytes()
    headers = {}
    if role:
        cookie, session = auth.create_session(
            role=role, credential_version=1, user_id=123 if role == "user" else None
        )
        client.cookies.set(auth.COOKIE_NAME, cookie)
        headers["X-CSRF-Token"] = session.csrf_token
    assert client.get("/webui/api/v1/deployment").status_code == status
    assert client.get(_TG_SETTINGS).status_code == status
    response = client.patch(
        _TG_SETTINGS, headers=headers, json={"version": "a" * 64, "disable": True}
    )
    assert response.status_code == status
    assert path.read_bytes() == before


def test_telegram_editor_roundtrip(
    telegram_editor: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, path = telegram_editor
    # Exercise the real audit middleware using a capturing in-memory DB sink.
    audit_db = MagicMock()
    audit_db.commit = AsyncMock()
    session_context = MagicMock()
    session_context.__aenter__.return_value = audit_db
    monkeypatch.setattr(app_module, "get_session", lambda: session_context)
    monkeypatch.setenv("YAWNBOT_SUPERVISED", "1")
    headers = _admin_csrf(client)
    initial = client.get(_TG_SETTINGS)
    data = initial.json()["data"]
    assert "old-fake" not in initial.text
    assert data["tokenConfigured"] and data["proxyConfigured"] and data["editable"]
    assert data["restartSupported"] and data["blockedReason"] is None
    version = data["version"]
    original = path.read_bytes()
    body = {"version": version, "token": "321:new-fake", "proxy": " "}
    assert client.patch(_TG_SETTINGS, json=body).status_code == 403  # noqa: PLR2004
    keep = client.patch(
        _TG_SETTINGS,
        headers=headers,
        json={"version": version, "token": "", "proxy": ""},
    )
    assert keep.json()["data"]["version"] == version
    assert path.read_bytes() == original
    changed = client.patch(_TG_SETTINGS, headers=headers, json=body)
    assert "new-fake" not in changed.text and "old-fake" not in changed.text
    data = changed.json()["data"]
    assert (
        data["pendingRestart"] and data["tokenConfigured"] and data["proxyConfigured"]
    )
    assert data["version"] != version
    text = path.read_text()
    assert "321:new-fake" in text and "http://old-fake.invalid" in text
    second = client.patch(
        _TG_SETTINGS,
        headers=headers,
        json={
            "version": data["version"],
            "proxy": "https://user:fake-pass@proxy.invalid:8080",
        },
    )
    assert "fake-pass" not in second.text and "proxy.invalid" not in second.text
    assert "fake-pass" in path.read_text()
    conflict = client.patch(_TG_SETTINGS, headers=headers, json=body)
    assert conflict.status_code == 409  # noqa: PLR2004
    final = client.patch(
        _TG_SETTINGS,
        headers=headers,
        json={
            "version": second.json()["data"]["version"],
            "disable": True,
            "clearProxy": True,
        },
    )
    data = final.json()["data"]
    assert (
        not data["tokenConfigured"]
        and not data["proxyConfigured"]
        and data["pendingRestart"]
    )
    text = path.read_text()
    assert 'TELEGRAM_BOT_TOKEN=""' in text and "TELEGRAM_PROXY=" not in text
    assert "TELEGRAM_BOTS=[]" in text and "# keep unrelated settings" in text
    records = [call.args[0] for call in audit_db.add.call_args_list]
    assert {row.result for row in records} == {"success", "failed"}
    assert all(row.resource_type == "telegram-settings" for row in records)
    assert all(
        row.detail == {"statusCode": code, "queryKeys": [], "actorRole": "admin"}
        for row, code in zip(records, [403, 200, 200, 200, 409, 200], strict=True)
    )
    for secret in ("old-fake", "new-fake", "fake-pass", "proxy.invalid"):
        assert secret not in str([vars(row) for row in records])



@pytest.mark.parametrize(
    ("location", "key", "value", "reason"),
    [
        ("process", "TELEGRAM_BOT_TOKEN", "", "override"),
        ("process", "TELEGRAM_BOT_MODE", "webhook", "override"),
        ("overlay", "TELEGRAM_BOT_MODE", "polling", "override"),
        ("overlay", "TELEGRAM_PROXY", "http://fake-pass.invalid", "override"),
        ("root", "PROXY", "http://fake-pass.invalid", "override"),
        ("root", "PROXY", "", "override"),
        ("root", "telegram_bot_token", "123:fake-pass", "override"),
        ("root", "TELEGRAM_BOTS", '[{"token":"888:fake-pass"}]', "multi_bot"),
        ("process", "TELEGRAM_BOTS", "broken-fake-pass", "multi_bot"),
    ],
)
def test_telegram_editor_refuses_shadowing(  # noqa: PLR0913,PLR0917
    telegram_editor: tuple[TestClient, Path],
    monkeypatch: pytest.MonkeyPatch,
    location: str,
    key: str,
    value: str,
    reason: str,
) -> None:
    client, path = telegram_editor
    headers = _admin_csrf(client)
    stale = client.get(_TG_SETTINGS).json()["data"]["version"]
    if location == "process":
        monkeypatch.setenv(key, value)
    elif location == "overlay":
        (path.parent / ".env.prod").write_text(f"{key}={value}\n")
    else:
        path.write_text(path.read_text() + f"{key}={value}\n")
    original = path.read_bytes()
    current = client.get(_TG_SETTINGS)
    assert "fake-pass" not in current.text
    if key == "PROXY":
        assert "fake-pass" not in client.get("/webui/api/v1/environment").text
    assert current.json()["data"]["blockedReason"] == reason
    assert current.json()["data"]["editable"] is False
    for version in {stale, current.json()["data"]["version"]}:
        resp = client.patch(
            _TG_SETTINGS, headers=headers, json={"version": version, "disable": True}
        )
        assert resp.status_code == 409 and "fake-pass" not in resp.text  # noqa: PLR2004
    assert path.read_bytes() == original


@pytest.mark.parametrize(
    "change",
    [
        {"token": "123:fake-pass", "disable": True},
        {"proxy": "http://fake-pass", "clearProxy": True},
        {"token": "bad fake-pass"},
        {"mode": "bad fake-pass"},
        {"proxy": "http://fake-pass.invalid:65536"},
        {"proxy": "invalid://fake-pass.invalid"},
        {"proxy": "http://fake-pass.invalid/resource"},
        {"token": {"fake-pass": "x"}},
        {"fake-pass": True},
    ],
)
def test_telegram_editor_rejects_invalid_changes_without_echo(
    telegram_editor: tuple[TestClient, Path], change: dict[str, object]
) -> None:
    client, path = telegram_editor
    headers = _admin_csrf(client)
    version = client.get(_TG_SETTINGS).json()["data"]["version"]
    before = path.read_bytes()
    response = client.patch(
        _TG_SETTINGS, headers=headers, json={"version": version, **change}
    )
    assert response.status_code == 422 and "fake-pass" not in response.text  # noqa: PLR2004
    assert path.read_bytes() == before


def test_telegram_editor_handles_managed_keys_and_driver_precondition(
    telegram_editor: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, path = telegram_editor
    headers = _admin_csrf(client)
    path.write_text("DRIVER=~fastapi\n")
    # The container bootstrap owns these keys. Old process values should not
    # mask edits to the managed root file for the next startup.
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:old-fake")
    monkeypatch.setenv("YAWNBOT_DOTENV_KEYS", "TELEGRAM_BOT_TOKEN")
    snap = client.get(_TG_SETTINGS).json()["data"]
    assert snap["editable"] and not snap["tokenConfigured"]
    response = client.patch(
        _TG_SETTINGS,
        headers=headers,
        json={"version": snap["version"], "token": "123:new-fake"},
    )
    assert response.status_code == 422 and "+~httpx" in response.text  # noqa: PLR2004
    assert "new-fake" not in response.text and "new-fake" not in path.read_text()


def test_webhook_mode_is_next_start_only_and_uses_provisioned_origin(
    telegram_editor: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, path = telegram_editor
    headers = _admin_csrf(client)
    origin = "https://unique-fixture.example.com:443/"
    # Deployment-side origin need not be stored in the managed file.
    monkeypatch.setenv("TELEGRAM_WEBHOOK_URL", origin)
    path.write_text("DRIVER=~fastapi+~httpx\nTELEGRAM_BOTS=[]\n")
    snapshot = client.get(_TG_SETTINGS)
    data = snapshot.json()["data"]
    assert data["mode"] == "polling" and data["webhookAvailable"]
    assert "unique-fixture" not in snapshot.text
    current = path.read_bytes()
    patch = {"version": data["version"], "mode": "webhook"}
    assert client.patch(_TG_SETTINGS, json=patch).status_code == 403  # noqa: PLR2004
    refused = client.patch(_TG_SETTINGS, headers=headers, json=patch)
    assert refused.status_code == 422  # noqa: PLR2004
    assert path.read_bytes() == current
    success = client.patch(
        _TG_SETTINGS, headers=headers, json={**patch, "token": "808:fixture"}
    )
    assert success.status_code == 200  # noqa: PLR2004
    saved = success.json()["data"]
    assert saved["mode"] == "webhook" and saved["pendingRestart"]
    assert "unique-fixture" not in success.text and "808:fixture" not in success.text
    assert (
        origin not in path.read_text()
        and 'TELEGRAM_BOT_MODE="webhook"' in path.read_text()
    )
    assert client.patch(_TG_SETTINGS, headers=headers, json=patch).status_code == 409  # noqa: PLR2004
    # When the admin removes the external URL, replacing the token fails, but
    # disabling and also recovering to polling require no usable webhook origin.
    monkeypatch.delenv("TELEGRAM_WEBHOOK_URL")
    current = path.read_bytes()
    replace = client.patch(
        _TG_SETTINGS,
        headers=headers,
        json={"version": saved["version"], "token": "808:new"},
    )
    assert replace.status_code == 422 and path.read_bytes() == current  # noqa: PLR2004
    disabled = client.patch(
        _TG_SETTINGS,
        headers=headers,
        json={"version": saved["version"], "disable": True},
    ).json()["data"]
    assert disabled["mode"] == "webhook" and not disabled["tokenConfigured"]
    restored = client.patch(
        _TG_SETTINGS,
        headers=headers,
        json={"version": disabled["version"], "mode": "polling"},
    ).json()["data"]
    assert restored["mode"] == "polling" and not restored["webhookAvailable"]


@pytest.mark.parametrize(
    "origin",
    [
        "http://unique-fixture.example.com",
        "https://user:do-not-echo@unique-fixture.example.com",
        "https://unique-fixture.example.com:1234",
        "https://unique-fixture.example.com/telegram",
        "https://unique-fixture.example.com?do-not-echo",
        "https://unique-fixture.example.com#fragment",
        "https://127.0.0.1",
        "https://localhost",
        "https://host.local",
    ],
)
def test_webhook_bad_origin_is_not_disclosed_or_activated(
    telegram_editor: tuple[TestClient, Path], origin: str
) -> None:
    client, path = telegram_editor
    headers = _admin_csrf(client)
    path.write_text(path.read_text() + f"TELEGRAM_WEBHOOK_URL={origin}\n")
    before = path.read_bytes()
    response = client.get(_TG_SETTINGS)
    data = response.json()["data"]
    assert not data["webhookAvailable"] and data["mode"] == "polling"
    failed = client.patch(
        _TG_SETTINGS,
        headers=headers,
        json={"version": data["version"], "mode": "webhook"},
    )
    assert failed.status_code == 422  # noqa: PLR2004
    env = client.get("/webui/api/v1/environment")
    entry = next(
        x for x in env.json()["data"]["entries"] if x["key"] == "TELEGRAM_WEBHOOK_URL"
    )
    assert entry["secret"] and entry["value"] is None and entry["defaultValue"] is None
    assert all(origin not in r.text for r in (response, failed, env))
    assert path.read_bytes() == before


def test_webhook_general_editor_cannot_set_callback_or_bypass_mode_preflight(
    telegram_editor: tuple[TestClient, Path],
) -> None:
    client, path = telegram_editor
    headers = _admin_csrf(client)
    version = client.get(_TG_SETTINGS).json()["data"]["version"]
    before = path.read_bytes()
    for key, value in [
        ("TELEGRAM_WEBHOOK_URL", "https://unique-fixture.example.com"),
        ("TELEGRAM_BOT_MODE", "webhook"),
    ]:
        response = client.patch(
            "/webui/api/v1/environment",
            headers=headers,
            json={"version": version, "changes": [{"key": key, "value": value}]},
        )
        assert response.status_code == 422  # noqa: PLR2004
        assert "unique-fixture" not in response.text
    assert path.read_bytes() == before


def test_generic_token_edit_respects_prospective_webhook_preflight(
    telegram_editor: tuple[TestClient, Path],
) -> None:
    client, path = telegram_editor
    headers = _admin_csrf(client)
    path.write_text('TELEGRAM_BOT_TOKEN=""\nTELEGRAM_BOT_MODE=webhook\n')
    before = path.read_bytes()
    version = client.get(_TG_SETTINGS).json()["data"]["version"]

    def write(value: str) -> int:
        reply = client.patch(
            "/webui/api/v1/environment",
            headers=headers,
            json={
                "version": version,
                "changes": [{"key": "TELEGRAM_BOT_TOKEN", "value": value}],
            },
        )
        assert "fixture" not in reply.text
        return reply.status_code

    assert write("808:fixture") == 422  # noqa: PLR2004
    assert path.read_bytes() == before
    assert write("") == 200  # noqa: PLR2004


def test_generic_editor_cannot_unmask_unprovisioned_single_bot(
    telegram_editor: tuple[TestClient, Path],
) -> None:
    client, path = telegram_editor
    headers = _admin_csrf(client)
    base = (
        "TELEGRAM_BOT_TOKEN=808:fixture\nTELEGRAM_BOT_MODE=webhook\n"
        "DRIVER=~fastapi+~httpx\n"
    )
    path.write_text(base + 'TELEGRAM_BOTS=[{"token":"900:fixture"}]\n')
    version = client.get(_TG_SETTINGS).json()["data"]["version"]
    reply = client.patch(
        "/webui/api/v1/environment",
        headers=headers,
        json={"version": version, "changes": [{"key": "TELEGRAM_BOTS", "value": "[]"}]},
    )
    assert reply.status_code == 422  # noqa: PLR2004
    assert "900:fixture" in path.read_text() and "fixture" not in reply.text
    path.write_text(base + "TELEGRAM_WEBHOOK_URL=https://hooks.example.com\n")
    version = client.get(_TG_SETTINGS).json()["data"]["version"]
    reply = client.patch(
        "/webui/api/v1/environment",
        headers=headers,
        json={"version": version, "changes": [{"key": "DRIVER", "value": "~fastapi"}]},
    )
    assert reply.status_code == 422  # noqa: PLR2004
    assert "+~httpx" in path.read_text()


def test_deployment_tracks_pending_changes_and_hides_connection_credentials(
    telegram_editor: tuple[TestClient, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, path = telegram_editor
    headers = _admin_csrf(client)
    monkeypatch.delenv("YAWN_PLATFORMS", raising=False)
    monkeypatch.setenv("ONEBOT_V11_ACCESS_TOKEN", "secret-access")
    monkeypatch.setenv("YAWN_GAME_WEREWOLF", "false")
    path.write_text(
        'YAWN_PLATFORMS=qq\nDRIVER=~fastapi+~websockets\n'
        'ONEBOT_V11_WS_URLS=["wss://example.test/ws?token=secret-ws"]\n'
        'ONEBOT_V11_API_ROOTS={"1":"https://example.test/secret-root"}\n'
        'TELEGRAM_BOT_TOKEN=808:fixture\nYAWN_GAME_RPG=true\n'
    )
    endpoint = "/webui/api/v1/deployment"
    env = "/webui/api/v1/environment"
    response = client.get(endpoint)
    assert "secret-" not in response.text and "fixture" not in response.text
    assert "secret-" not in client.get(env).text
    data = response.json()["data"]
    assert data["qq"] == {"token": True, "tokenLocked": True, "ws": True, "api": True}
    assert data["selectedMode"] == "qq" and not data["httpClient"]
    assert data["suggestedDriver"] == "~fastapi+~websockets+~httpx"
    games = {pack["id"]: pack for pack in data["games"]}
    assert games["werewolf"]["locked"] and not games["werewolf"]["selected"]
    assert games["rpg"]["selected"]
    changes = [{"key": "YAWN_PLATFORMS", "value": "both"}]
    patch = {"version": data["version"], "changes": changes}
    assert client.patch(env, headers=headers, json=patch).status_code == 422  # noqa: PLR2004
    changes.append({"key": "DRIVER", "value": data["suggestedDriver"]})
    assert client.patch(env, headers=headers, json=patch).is_success
    assert client.patch(env, headers=headers, json=patch).status_code == 409  # noqa: PLR2004
    updated = client.get(endpoint).json()["data"]
    assert updated["selectedMode"] == "both" and updated["httpClient"]
    assert updated["mode"] == data["mode"] and updated["version"] != data["version"]
    patch = {"version": updated["version"], "changes": [
        {"key": "ONEBOT_V11_WS_URLS", "value": '["https://example.test/secret-invalid"]'}
    ]}
    response = client.patch(env, headers=headers, json=patch)
    assert response.status_code == 422 and "secret-invalid" not in response.text  # noqa: PLR2004
    assert "secret-ws" in path.read_text()
