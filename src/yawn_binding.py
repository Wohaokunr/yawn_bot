"""共享命令边界，供适配器在事件日志、引用和模型调用之前识别绑定码。"""

import re

BIND = "/绑定账号"
CONFIRM = "/确认绑定"
UNBIND = "/解除绑定"
STATUS = "/绑定状态"
BINDING_COMMANDS = (BIND, CONFIRM, STATUS, UNBIND)
BINDING_CODE = re.compile(r"ybm_[a-z0-9]{24}")


def binding_command(text: str) -> bool:
    words = text.split(maxsplit=1)
    return bool(words and words[0] in BINDING_COMMANDS)
