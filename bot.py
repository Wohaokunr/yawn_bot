"""YawnBot entry point picked by `nb run`, with safe logs before NoneBot init."""

import sys
from importlib import import_module
from pathlib import Path

import nonebot

from src.yawn_log_guard import install_safe_logging
from src.yawn_runtime import configure_telegram, deployment

if sys.version_info >= (3, 11):
    import tomllib
else:  # Python 3.10, also pulled in by NoneBot.
    import tomli as tomllib


def main() -> None:
    install_safe_logging()
    nonebot.init()
    project = Path(__file__).with_name("pyproject.toml")
    with project.open("rb") as stream:
        config = tomllib.load(stream)["tool"]["nonebot"]

    # Mirror nb-cli's generated launcher and keep pyproject the only source of
    # adapter and plugin registration. No startup hook is run until nonebot.run.
    driver = nonebot.get_driver()
    if deployment().yawn_platforms != "qq":
        configure_telegram(driver.config.model_dump())
    for package in config.get("adapters", {}).values():
        for item in package:
            if not deployment().accepts_adapter(item["module_name"]):
                continue
            module = import_module(item["module_name"])
            driver.register_adapter(module.Adapter)
    if builtin := config.get("builtin_plugins"):
        nonebot.load_builtin_plugins(*builtin)
    nonebot.load_from_toml(str(project))
    nonebot.run()


if __name__ == "__main__":
    main()
