"""群内能力快照。平台适配器负责探测并填充。"""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class BotGroupCapabilities:
    role: str
    can_manage: bool
    actions: frozenset[str]

    def has(self, action: str) -> bool:
        return action in self.actions
