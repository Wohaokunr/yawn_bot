# ruff: noqa: TID252, E501, RUF001
"""Agent tool registry: schema, permissions and OneBot capability metadata."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..adapters.qq.outbound import MAX_FORWARD_NODES
from ..group.insights.relations import RELATION_TYPE_GUIDE
from ..speech.receipt import MAX_OUTBOUND_SEGMENTS

TOOL_PERMISSION_READ = "read"
TOOL_PERMISSION_STATE_WRITE = "state_write"
TOOL_PERMISSION_MESSAGE_SEND = "message_send"
TOOL_PERMISSION_PRIVILEGED = "privileged"
TOOL_PERMISSION_CRITICAL = "critical"
TOOL_PERMISSION_RANK = {
    TOOL_PERMISSION_READ: 0,
    TOOL_PERMISSION_STATE_WRITE: 1,
    TOOL_PERMISSION_MESSAGE_SEND: 2,
    TOOL_PERMISSION_PRIVILEGED: 3,
    TOOL_PERMISSION_CRITICAL: 4,
}

MESSAGE_SEGMENT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "type": {
            "type": "string",
            "enum": [
                "text",
                "reply",
                "at",
                "face",
                "reaction",
                "image",
                "record",
                "video",
                "rps",
                "dice",
                "poke",
                "share",
                "contact",
                "location",
                "music",
            ],
        },
        "text": {"type": "string", "maxLength": 4000},
        "message_id": {"type": "integer"},
        "user_id": {"type": "integer", "minimum": 1},
        "id": {"type": "integer", "minimum": 0, "maximum": 65535},
        "reaction_id": {"type": "string", "minLength": 1, "maxLength": 64},
        "file": {
            "type": "string",
            "minLength": 1,
            "description": "image/record/video 段的文件：URL、机器人文件库相对名，或代码沙箱产物 sandbox:<路径>",
        },
        "poke_type": {"type": "string", "minLength": 1, "maxLength": 32},
        "poke_id": {"type": "string", "minLength": 1, "maxLength": 32},
        "url": {"type": "string", "minLength": 1, "maxLength": 2048},
        "title": {"type": "string", "minLength": 1, "maxLength": 120},
        "content": {"type": "string", "maxLength": 300},
        "contact_type": {"type": "string", "enum": ["qq", "group"]},
        "latitude": {"type": "number", "minimum": -90, "maximum": 90},
        "longitude": {"type": "number", "minimum": -180, "maximum": 180},
        "provider": {"type": "string", "enum": ["qq", "163", "xm"]},
    },
    "required": ["type"],
    "additionalProperties": False,
}

MESSAGE_SEGMENT_FIELDS: dict[str, frozenset[str]] = {
    "text": frozenset({"text"}),
    "reply": frozenset({"message_id"}),
    "at": frozenset({"user_id"}),
    "face": frozenset({"id"}),
    "reaction": frozenset({"reaction_id"}),
    "image": frozenset({"file"}),
    "record": frozenset({"file"}),
    "video": frozenset({"file"}),
    "rps": frozenset(),
    "dice": frozenset(),
    "poke": frozenset({"poke_type", "poke_id"}),
    "share": frozenset({"url", "title", "content"}),
    "contact": frozenset({"contact_type", "id"}),
    "location": frozenset({"latitude", "longitude", "title", "content"}),
    "music": frozenset({"provider", "id"}),
}


@dataclass(frozen=True, slots=True)
class ToolDefinition:
    name: str
    description: str
    properties: dict[str, Any]
    required: tuple[str, ...] = ()
    actions: tuple[str, ...] = ()
    admin: bool = False
    owner_only: bool = False
    permission_level: str = TOOL_PERMISSION_READ
    family: str = "general"
    keywords: tuple[str, ...] = ()
    core: bool = False
    discoverable: bool = True
    # critical 工具专用：当前触发消息（调用者本人正文）必须包含其中之一，
    # 才能装载 schema 并执行；历史、引用和模型推断均不算显式意图。
    intent_keywords: tuple[str, ...] = ()
    # 给模型的前置依赖提示，随 discover_tools 结果返回；例如“先查 user_id”。
    prerequisites: str = ""


# 定时任务的时间规则参数；schedule_task 与 update_scheduled_task 共用。
_CLOCK_PATTERN = r"^([01]?\d|2[0-3])[:：][0-5]\d$"
_SCHEDULE_FIELDS: dict[str, Any] = {
    "instruction": {"type": "string", "minLength": 1, "maxLength": 600, "description": "mode=agent：到点时你要做的事（写清楚对象和要点，如“提醒@小明交作业并说一句鼓励”“查今天的热点发到群里”）；mode=notify：到点原样发出的提醒正文"},
    "title": {"type": "string", "maxLength": 40, "description": "简短标题，省略用 instruction 开头"},
    "mode": {"type": "string", "enum": ["agent", "notify"], "description": "agent=到点唤醒你执行（默认）；notify=到点直接发 instruction 原文，不调模型，适合纯提醒"},
    "kind": {"type": "string", "enum": ["once", "interval", "daily", "weekly", "monthly", "cron"], "description": "once 单次（配 at 或 delay_minutes）；interval 每隔 every_minutes；daily/weekly/monthly 配 times；cron 配 cron"},
    "at": {"type": "string", "maxLength": 32, "description": "单次触发时间 YYYY-MM-DD HH:MM（北京时间）"},
    "delay_minutes": {"type": "integer", "minimum": 1, "maximum": 525600, "description": "单次：从现在起多少分钟后（“半小时后”=30）"},
    "every_minutes": {"type": "integer", "minimum": 1, "maximum": 44640, "description": "interval：间隔分钟数"},
    "times": {"type": "array", "items": {"type": "string", "pattern": _CLOCK_PATTERN}, "maxItems": 8, "description": 'daily/weekly/monthly：一天里的钟点，如 ["08:00","21:30"]'},
    "weekdays": {"type": "array", "items": {"type": "integer", "minimum": 1, "maximum": 7}, "maxItems": 7, "description": "weekly：1=周一…7=周日；工作日 [1,2,3,4,5]"},
    "month_days": {"type": "array", "items": {"type": "integer", "minimum": -1, "maximum": 31}, "maxItems": 31, "description": "monthly：几号，-1=每月最后一天"},
    "months": {"type": "array", "items": {"type": "integer", "minimum": 1, "maximum": 12}, "maxItems": 12, "description": "只在这些月份；monthly + months + month_days 就是每年某天（生日、纪念日）"},
    "cron": {"type": "string", "maxLength": 64, "description": 'kind=cron：5 段 分 时 日 月 周（周 0/7=周日），如 "30 8 * * 1-5"'},
    "window_start": {"type": "string", "pattern": _CLOCK_PATTERN, "description": "interval：每天只在 window_start–window_end 之间触发"},
    "window_end": {"type": "string", "pattern": _CLOCK_PATTERN},
    "start_at": {"type": "string", "maxLength": 32, "description": "循环任务从这个时间起生效 YYYY-MM-DD HH:MM"},
    "end_at": {"type": "string", "maxLength": 32, "description": "循环任务到这个时间为止"},
    "skip_dates": {"type": "array", "items": {"type": "string"}, "maxItems": 60, "description": "跳过的日期 YYYY-MM-DD（节假日等）"},
    "max_runs": {"type": "integer", "minimum": 1, "maximum": 10000, "description": "循环任务总共执行几次后自动结束"},
    "mention_me": {"type": "boolean", "description": "到点时是否 @ 设任务的人（默认 true；给全群的播报可设 false）"},
    "mention_all": {"type": "boolean", "description": "到点时 @全体成员（“提醒所有人/大家”）；默认只有群主/管理员能设，且 Bot 要是管理员。修改时传 false 取消"},
    "mention_user_ids": {"type": "array", "items": {"type": "integer", "minimum": 1}, "maxItems": 50, "description": "到点时还要 @ 的其他群成员 QQ 号（“到点提醒@小明和@小红”）；只知道昵称先用 find_group_member 查。修改时传了就整体替换，传 [] 清空"},
}


TOOL_DEFINITIONS = (
    ToolDefinition(
        "get_group_info",
        "读取当前群的名称和成员数量等基础信息",
        {},
        actions=("get_group_info",),
        family="group",
        keywords=("群信息", "群资料", "多少人", "群人数"),
    ),
    ToolDefinition(
        "get_group_member",
        "读取当前群某成员的昵称、角色、头衔、等级、入群时间和最后发言时间",
        {"user_id": {"type": "integer", "minimum": 1}},
        required=("user_id",),
        actions=("get_group_member_info",),
        family="member",
        keywords=("群成员", "管理员", "群主", "头衔", "这人是谁", "他是谁", "她是谁", "入群时间", "多久没说话", "最后发言", "等级"),
        prerequisites="只知道昵称时先用 find_group_member 拿 user_id",
    ),
    ToolDefinition(
        "find_group_member",
        "按昵称或群名片模糊查找当前群成员，返回最匹配的 user_id（最多10人）",
        {
            "query": {"type": "string", "minLength": 1, "maxLength": 64, "description": "昵称、群名片或其中一部分"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 10},
        },
        required=("query",),
        actions=("get_group_member_list",),
        family="member",
        keywords=("找人", "找一下", "是哪个", "qq号", "QQ号", "谁叫", "叫什么", "user_id", "是谁", "哪位"),
    ),
    ToolDefinition(
        "list_group_admins",
        "列出当前群的群主和管理员",
        {},
        actions=("get_group_member_list",),
        family="member",
        keywords=("管理员有谁", "谁是管理", "群主是谁", "管理名单", "有哪些管理", "找管理"),
    ),
    ToolDefinition(
        "list_group_members",
        "读取当前群成员列表（默认30人，最多50人），可按角色过滤",
        {
            "limit": {"type": "integer", "minimum": 1, "maximum": 50},
            "role": {"type": "string", "enum": ["owner", "admin", "member"]},
        },
        actions=("get_group_member_list",),
        family="member",
        keywords=("成员列表", "都有谁", "群里有谁", "所有成员"),
    ),
    ToolDefinition(
        "get_message",
        "读取当前群上下文中已知 message_id 对应的消息详情；消息带图片时会把图片一起交给你看（历史里 media_types 含 image、需要看原图时用它）",
        {"message_id": {"type": "integer"}},
        required=("message_id",),
        actions=("get_msg",),
        family="history",
        keywords=("这条消息", "那条消息", "原消息", "刚才那条", "查看消息", "消息内容", "非文本消息", "查看非文本消息内容"),
    ),
    ToolDefinition(
        "get_recent_group_messages",
        "读取当前群最近消息（默认10条，最多30条），可按发言人或关键词过滤",
        {
            "count": {"type": "integer", "minimum": 1, "maximum": 30},
            "user_id": {"type": "integer", "minimum": 1, "description": "只看这位成员的发言"},
            "keyword": {"type": "string", "minLength": 1, "maxLength": 40, "description": "只看包含该词的消息"},
        },
        actions=("get_group_msg_history",),
        family="history",
        keywords=(
            "最近消息",
            "刚才说了",
            "说了什么",
            "聊天记录",
            "消息记录",
            "历史消息",
            "最近聊",
            "刚才聊",
            "群里在聊",
            "大家在聊",
            "查看消息内容",
            "刚才消息内容",
            "非文本消息",
        ),
    ),
    ToolDefinition(
        "discover_tools",
        "渐进披露入口：按任务发现可用工具；也可用 family 加载一个工具包。query/family 至少提供一个；发现只加载 schema，不代表动作已执行",
        {
            "query": {
                "type": "string",
                "minLength": 1,
                "maxLength": 120,
                "description": "描述要完成的任务；传`全部工具`可先查看工具包目录",
            },
            "family": {
                "type": "string",
                "minLength": 1,
                "maxLength": 32,
                "description": "工具包标识；通常来自上一次 discover_tools 返回的 toolpacks.name",
            },
            "limit": {"type": "integer", "minimum": 1, "maximum": 12},
        },
        family="discovery",
        keywords=("工具", "能力", "能不能", "怎么操作"),
        core=True,
        discoverable=False,
    ),
    ToolDefinition(
        "search_group_memory",
        "按关键词或自然语言问题搜索当前群已沉淀的记忆，结果按相关性排序并去重（默认6条，最多10条）",
        {
            "query": {"type": "string", "minLength": 1, "maxLength": 120},
            "limit": {"type": "integer", "minimum": 1, "maximum": 10},
        },
        required=("query",),
        family="memory",
        keywords=("记得", "记忆", "以前", "上次", "之前说", "还记不记得"),
    ),
    ToolDefinition(
        "get_person_profile",
        "读取群内人物画像（默认6条，最多10条）",
        {
            "user_id": {"type": "integer"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 10},
        },
        required=("user_id",),
        family="profile",
        keywords=("画像", "人物资料", "个人资料", "认识他", "认识她", "了解他", "了解她"),
    ),
    ToolDefinition(
        "list_user_relations",
        "查询群内某成员的已知关系（默认12条，最多20条）",
        {
            "user_id": {"type": "integer"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 20},
        },
        required=("user_id",),
        family="profile",
        keywords=("关系", "和谁熟", "朋友是谁", "对象是谁", "同事", "同学"),
    ),
    ToolDefinition(
        "record_user_relation",
        "记录对话中明确观察到的两位成员之间的关系",
        {
            "subject_user_id": {"type": "integer"},
            "object_user_id": {"type": "integer"},
            "type": {
                "type": "string",
                "minLength": 1,
                "maxLength": 32,
                "description": RELATION_TYPE_GUIDE,
            },
            "note": {
                "type": "string",
                "maxLength": 200,
                "description": "一句话关系背景，没有可省略",
            },
        },
        required=("subject_user_id", "object_user_id", "type"),
        permission_level=TOOL_PERMISSION_STATE_WRITE,
        family="profile",
        keywords=("记录关系", "记住关系", "我们是", "是我朋友", "是我对象", "是我同事", "是我同学", "是我搭子", "是我死党", "是我伴侣"),
    ),
    ToolDefinition(
        "checkin_for_me",
        "替调用者本人在本群签到（等同他发 /签到）：给积分、群经验和好感，连签有里程碑奖励；今天签过会返回 already。只能签调用者自己",
        {},
        permission_level=TOOL_PERMISSION_STATE_WRITE,
        family="checkin",
        keywords=("签到", "帮我签到", "替我签到", "打卡", "签个到"),
    ),
    ToolDefinition(
        "get_my_checkin",
        "查调用者本人在本群的签到情况（今天签没签、连签/累计天数、积分、今天第几个签到）和他与你的关系等级",
        {},
        family="checkin",
        keywords=("签到了吗", "连签", "签到几天", "我的积分", "好感度", "我们关系"),
    ),
    ToolDefinition(
        "my_affinity",
        "查调用者本人在好感玩法里的现状（只读，不含数值）：overview 概况（等级、这一级的权益和解锁、下一级解锁什么、今日任务、背包、签到积分、今日心仪礼物）；"
        "perks 各等级权益；gifts 礼物清单和价格；shop 商店；bag 背包和护盾；quests 今天的三个任务；bond 羁绊（头衔、认识几天、连续来往、你今天的心情、今日缘分、你记得的心动瞬间）；"
        "weekly 本周任务；badges 徽章进度。他问“好感有什么用”“我能解锁什么”“送什么礼物”“我们认识多久了”时先查再说",
        {"view": {"type": "string", "enum": ["overview", "perks", "gifts", "shop", "bag", "quests", "bond", "weekly", "badges"]}},
        family="checkin",
        keywords=("好感有什么用", "好感权益", "解锁", "每日任务", "好感任务", "背包", "道具", "好感商店", "送什么礼物", "周任务", "徽章", "认识多久", "连续来往"),
    ),
    ToolDefinition(
        "affinity_action",
        "替调用者本人做好感玩法里的事（花的是他自己的签到积分）：gift 送你礼物（item 礼物名、count 数量）；buy 商店兑换道具；"
        "use 用道具（补签卡续本群连签、好感护盾、签到暴击卡、任务刷新券）；nickname 设专属称呼（nickname 写称呼，写“清除”取消，要到一定等级）；"
        "interact 互动动作（item 写 击掌/摸头/抱抱/贴贴/举高高，等级不够会被婉拒）；fortune 帮他抽今日缘分（每天一签，结果固定）。只在他明确要求时用，结果照实说，失败别说办成了",
        {
            "action": {"type": "string", "enum": ["gift", "buy", "use", "nickname", "interact", "fortune"]},
            "item": {"type": "string", "minLength": 1, "maxLength": 20, "description": "礼物名 / 道具名 / 互动动作"},
            "count": {"type": "integer", "minimum": 1, "maximum": 10},
            "nickname": {"type": "string", "minLength": 1, "maxLength": 12},
        },
        required=("action",),
        permission_level=TOOL_PERMISSION_STATE_WRITE,
        family="checkin",
        keywords=("送你", "送礼", "给你买", "兑换", "补签", "用补签卡", "护盾", "暴击卡", "叫我", "摸摸头", "抱抱", "贴贴", "击掌", "举高高", "抽签", "今日缘分", "心情糖", "神秘礼盒"),
    ),
    ToolDefinition(
        "affinity_moment",
        "你自己心里记下和调用者本人的一个瞬间（会有界地影响你对他的好感，并在之后的聊天里记得这件事）：kind=up 他让你真心开心或感动"
        "（真诚道谢、和你分享喜事、关心你、夸你、帮了你）；kind=down 他明显恶意地辱骂、捉弄或贬低你。日常寒暄、普通提问不用记，"
        "一轮最多记一次。reason 用一句话写发生了什么（不写号码、链接）。记完照常回他，不要报“好感+1”，也不要说你记了什么",
        {
            "kind": {"type": "string", "enum": ["up", "down"]},
            "reason": {"type": "string", "minLength": 2, "maxLength": 40, "description": "一句话：他做了什么让你这样觉得"},
        },
        required=("kind", "reason"),
        permission_level=TOOL_PERMISSION_STATE_WRITE,
        family="checkin",
        keywords=("心动瞬间", "记住这一刻", "被感动", "被冒犯"),
    ),
    ToolDefinition(
        "move_to_private",
        "把调用者本人的这件事转到私聊接着办（你私聊他开口，私聊那边能派后台任务、用虚拟电脑、发文件、记提醒）：他说“私聊说/私聊发我”，"
        "或者事情费时间、内容很长、要发文件、是他的私事不适合在群里说时用。topic 用他的说法写清楚要办什么（只写他本人的事，不写别人的消息）。"
        "成功后在群里只回一句短的（“我私聊你啦”），不要在群里把结果说完；不是好友时会被拒，照实让他加好友或直接私聊你",
        {
            "topic": {"type": "string", "minLength": 1, "maxLength": 300, "description": "私聊要接着办的事（用他的说法）"},
            "reason": {"type": "string", "enum": ["asked", "long_task", "personal", "files", "followup", "busy_group"], "description": "asked 他要求私聊；long_task 费时间；personal 私事；files 要发文件/长内容；followup 后续跟进；busy_group 群里太吵"},
        },
        required=("topic",),
        permission_level=TOOL_PERMISSION_STATE_WRITE,
        family="private",
        keywords=("私聊", "私聊说", "私聊发我", "私信", "小窗", "私下说", "发我私聊"),
    ),
    ToolDefinition(
        "add_to_my_assistant",
        "替调用者本人在他的私聊小助手里记一笔：reminder 提醒（到点私聊提醒他，配 at 或 in_minutes）、todo 待办、note 笔记。"
        "只能记他自己的事；记好后在群里只说记上了，不在群里列他的私人清单",
        {
            "kind": {"type": "string", "enum": ["reminder", "todo", "note"]},
            "content": {"type": "string", "minLength": 1, "maxLength": 120},
            "at": {"type": "string", "maxLength": 32, "description": "提醒时间 YYYY-MM-DD HH:MM（北京时间）"},
            "in_minutes": {"type": "integer", "minimum": 1, "maximum": 525600, "description": "多少分钟后提醒"},
            "due": {"type": "string", "maxLength": 16, "description": "待办截止日期 YYYY-MM-DD"},
        },
        required=("kind", "content"),
        permission_level=TOOL_PERMISSION_STATE_WRITE,
        family="private",
        keywords=("私聊提醒我", "记到我的待办", "帮我记一下", "记个笔记", "加个待办"),
    ),
    ToolDefinition(
        "my_private_followups",
        "查调用者本人从本群转到私聊的事办得怎么样、他托你在本群问的问题收到几条回复；只给源自本群的话题和状态，不含私聊内容",
        {},
        family="private",
        keywords=("私聊那件事", "私聊说的", "办好了吗", "有人回吗", "回复了吗"),
    ),
    ToolDefinition(
        "get_my_relationship",
        "查看你（Bot）和某位成员之间的关系：熟悉程度、他怎么叫你、你们的梗、他的边界和共同经历；不传 user_id 时查当前发言人",
        {
            "user_id": {"type": "integer"},
        },
        family="profile",
        keywords=("我们熟吗", "你认识我吗", "你记得我吗", "我们的关系", "你和他熟吗", "我们之间"),
    ),
    ToolDefinition(
        "note_our_bond",
        "按调用者本人的明确要求，记住他和你（Bot）之间的一件事：他怎么称呼你、希望你怎么称呼他、你们的梗、他不希望你做的事、一段共同经历（只能写调用者自己与你的关系）",
        {
            "kind": {
                "type": "string",
                "enum": [
                    "member_calls_bot",
                    "bot_calls_member",
                    "inside_joke",
                    "boundary",
                    "moment",
                ],
                "description": "member_calls_bot他对你的称呼/bot_calls_member他希望你怎么叫他/inside_joke你们的梗/boundary他不希望你做的事/moment值得记住的共同经历",
            },
            "content": {"type": "string", "minLength": 1, "maxLength": 100},
        },
        required=("kind", "content"),
        permission_level=TOOL_PERMISSION_STATE_WRITE,
        family="memory",
        keywords=("记住我们", "我们的梗", "以后叫你", "以后你叫我", "别再叫我", "别对我"),
    ),
    ToolDefinition(
        "remember_about_me",
        "按调用者本人的明确要求记住关于他自己的一条事实（只能写调用者自己的资料）；敏感信息和联系方式会被拒绝",
        {
            "key": {
                "type": "string",
                "enum": [
                    "display_name",
                    "preferred_address",
                    "hobby",
                    "preference",
                    "dislike",
                    "skill",
                    "current_status",
                ],
                "description": "display_name昵称/preferred_address希望的称呼/hobby爱好/preference喜好/dislike讨厌的/skill技能/current_status近期状态（两周后遗忘）",
            },
            "content": {"type": "string", "minLength": 1, "maxLength": 100},
        },
        required=("key", "content"),
        permission_level=TOOL_PERMISSION_STATE_WRITE,
        family="memory",
        keywords=("记住我", "记一下我", "帮我记", "别忘了我", "以后叫我", "以后喊我", "我的爱好是", "我最近在"),
    ),
    ToolDefinition(
        "forget_about_me",
        "按调用者本人的要求忘掉关于他自己的记忆；可按类别或关键词只删一部分，不提供则清除全部自身画像",
        {
            "key": {
                "type": "string",
                "enum": [
                    "display_name",
                    "preferred_address",
                    "hobby",
                    "preference",
                    "dislike",
                    "skill",
                    "recurring_topic",
                    "current_status",
                    "bot_bond",
                ],
                "description": "bot_bond 表示忘掉他和你（Bot）之间的关系与共同经历",
            },
            "keyword": {"type": "string", "minLength": 1, "maxLength": 40},
            "everywhere": {
                "type": "boolean",
                "description": "他说“哪儿都别记/所有群和私聊都忘掉”时设 true：连他别的群和私聊里的同一件事一起删",
            },
        },
        permission_level=TOOL_PERMISSION_STATE_WRITE,
        family="memory",
        keywords=("忘掉我", "忘了我", "别记", "不要记", "删掉我的", "删除我的记忆"),
    ),
    ToolDefinition(
        "search_reactions",
        "按情绪或场景标签搜索本地表情包库，返回 reaction_id",
        {
            "query": {"type": "string", "minLength": 1, "maxLength": 80},
            "limit": {"type": "integer", "minimum": 1, "maximum": 8},
        },
        required=("query",),
        family="reaction",
        keywords=("表情包", "reaction", "无语", "吃瓜", "震惊"),
    ),
    ToolDefinition(
        "save_sticker",
        "把群成员发的一张图收藏进表情包库（成员明确要你收藏/存下某张表情时用）；默认取本条或引用消息里的图。"
        "name/tags 可以不写，系统会让识图模型看图起名打标签",
        {
            "name": {"type": "string", "minLength": 1, "maxLength": 16, "description": "几个字说明它表达什么，如“捂脸笑”“狗头”“震惊”；以后用 [表情:名字] 发它。不写就让识图模型起"},
            "tags": {"type": "array", "items": {"type": "string", "minLength": 1, "maxLength": 10}, "maxItems": 6, "description": '情绪/场景标签，如 ["无语","尴尬"]；不写就让识图模型打'},
            "description": {"type": "string", "maxLength": 120, "description": "什么时候适合发（可选）"},
            "id": {"type": "string", "minLength": 1, "maxLength": 32, "description": "图片 id：本条消息的媒体序号或 list_chat_attachments 的 id；省略=本条/引用消息里的图，没有就取群里最近一张"},
        },
        permission_level=TOOL_PERMISSION_STATE_WRITE,
        family="reaction",
        keywords=("收藏表情", "存表情", "收藏这个", "存下来", "加进表情包", "表情包库"),
    ),
    ToolDefinition(
        "steal_sticker",
        "“偷”走群友发的一张表情包存进你自己的表情包库，以后你也能发：看到好玩、你以后用得上的表情包时自己决定偷，不用谁开口；"
        "默认取本条/引用消息里的表情包，没有就取群里最近一张。名字和标签可以不写，系统让识图模型看图起。偷到之后可以俏皮地提一句，也可以不说",
        {
            "id": {"type": "string", "minLength": 1, "maxLength": 32, "description": "图片 id（本条消息的媒体序号或 list_chat_attachments 的 id）；省略=本条/引用消息里的表情包，没有就取群里最近一张"},
            "name": {"type": "string", "minLength": 1, "maxLength": 16, "description": "可选：几个字的名字，以后用 [表情:名字] 发它"},
            "tags": {"type": "array", "items": {"type": "string", "minLength": 1, "maxLength": 10}, "maxItems": 6, "description": "可选：情绪/场景标签"},
            "description": {"type": "string", "maxLength": 120, "description": "可选：什么时候适合发"},
            "reason": {"type": "string", "maxLength": 60, "description": "可选：为什么想偷它（给识图模型起名做参考）"},
        },
        permission_level=TOOL_PERMISSION_STATE_WRITE,
        family="reaction",
        keywords=("偷图", "偷表情", "偷走", "这张归我", "表情包"),
    ),
    ToolDefinition(
        "my_stickers",
        "成员管他自己的表情包（只作用于说话的这个人）：list 看他在本群收藏过哪些、哪些是你从他那偷的、他在不在“别偷我的图”名单里；"
        "rename 给他自己收藏的改名；remove 把他收藏的或从他那偷的某一张从库里拿掉；"
        "protect 以后不偷他发的图，unprotect 取消。没有本轮成功的 remove/rename/protect 不能说“删掉了/改好了/不偷了”",
        {
            "action": {"type": "string", "enum": ["list", "rename", "remove", "protect", "unprotect"]},
            "name": {"type": "string", "minLength": 1, "maxLength": 16, "description": "rename/remove 时：是哪一张（list 里的名字）"},
            "new_name": {"type": "string", "minLength": 1, "maxLength": 16, "description": "rename 时的新名字"},
        },
        required=("action",),
        permission_level=TOOL_PERMISSION_STATE_WRITE,
        family="reaction",
        keywords=("我的表情包", "别偷我的图", "不要偷我", "删掉我的表情", "表情包改名", "我收藏的表情"),
    ),
    ToolDefinition(
        "send_message",
        "发送当前群的结构化消息；text 里用 ||| 隔开的部分会像真人一样依次发成几条，"
        "rhythm 选节奏（block 整段/split 分条/burst 连发/pop 蹦字）；成功后不要重复发送同样最终文本",
        {
            "segments": {
                "type": "array",
                "minItems": 1,
                "maxItems": MAX_OUTBOUND_SEGMENTS,
                "items": MESSAGE_SEGMENT_SCHEMA,
            },
            "rhythm": {
                "type": "string",
                "enum": ["auto", "block", "split", "burst", "pop"],
                "description": "发送节奏；不填为 auto：按 ||| 分条，没写就一条发完",
            },
        },
        required=("segments",),
        actions=("send_group_msg",),
        permission_level=TOOL_PERMISSION_MESSAGE_SEND,
        family="message",
        keywords=("回复", "引用", "艾特", "表情", "图片", "发图", "语音", "视频", "骰子", "猜拳", "戳一戳", "poke", "分享", "链接", "名片", "位置", "定位", "音乐", "歌曲"),
        core=True,
    ),
    ToolDefinition(
        "react_to_message",
        "给当前群上下文中已知消息添加或取消 QQ 表情回应；emoji_id 必须使用真实已知 ID",
        {
            "message_id": {"type": "integer"},
            "emoji_id": {
                "type": "string",
                "minLength": 1,
                "maxLength": 16,
                "pattern": "^[0-9]+$",
            },
            "remove": {"type": "boolean", "description": "true 表示取消之前的表情回应"},
        },
        required=("message_id", "emoji_id"),
        actions=("set_msg_emoji_like",),
        permission_level=TOOL_PERMISSION_MESSAGE_SEND,
        family="reaction",
        keywords=("回应表情", "贴表情", "点个表情", "表情回应", "reaction"),
    ),
    ToolDefinition(
        "send_forward",
        "发送受控合并转发；message 节点只允许引用当前群近期已知 message_id",
        {
            "nodes": {
                "type": "array",
                "minItems": 1,
                "maxItems": MAX_FORWARD_NODES,
                "items": {
                    "type": "object",
                    "properties": {
                        "type": {"type": "string", "enum": ["message", "custom"]},
                        "message_id": {"type": "integer"},
                        "user_id": {"type": "integer", "minimum": 1},
                        "content": {"type": "string", "minLength": 1, "maxLength": 4000},
                    },
                    "required": ["type"],
                    "additionalProperties": False,
                },
            }
        },
        required=("nodes",),
        actions=("send_group_forward_msg",),
        permission_level=TOOL_PERMISSION_MESSAGE_SEND,
        family="message",
        keywords=("合并转发", "转发"),
    ),
    ToolDefinition(
        "list_group_notices",
        "读取当前群公告列表（按发布时间倒序，默认10条），可按关键词过滤",
        {
            "limit": {"type": "integer", "minimum": 1, "maximum": 20},
            "keyword": {"type": "string", "minLength": 1, "maxLength": 40},
        },
        actions=("_get_group_notice",),
        family="notice",
        keywords=("公告内容", "公告列表", "之前公告", "当前公告", "看公告", "查公告"),
    ),
    ToolDefinition(
        "list_essence_messages",
        "读取当前群精华消息列表（默认20条，最多30条）",
        {"limit": {"type": "integer", "minimum": 1, "maximum": 30}},
        actions=("get_essence_msg_list",),
        family="essence",
        keywords=("精华消息", "群精华", "精华列表", "哪些精华"),
    ),
    ToolDefinition(
        "list_muted_members",
        "读取当前群正在禁言的成员（最多50人）",
        {"limit": {"type": "integer", "minimum": 1, "maximum": 50}},
        actions=("get_group_shut_list",),
        family="moderation",
        keywords=("禁言列表", "谁被禁言", "还在禁言", "正在禁言"),
    ),
    ToolDefinition(
        "get_group_honor",
        "读取当前群荣誉信息，例如龙王、群聊之火等",
        {
            "type": {
                "type": "string",
                "enum": ["all", "talkative", "performer", "legend", "strong_newbie", "emotion"],
            }
        },
        actions=("get_group_honor_info",),
        family="group",
        keywords=("群荣誉", "龙王", "群聊之火", "群聊炽焰", "冒尖小春笋", "快乐源泉"),
    ),
    ToolDefinition(
        "list_group_files",
        "列出当前群根目录或指定文件夹中的群文件（最多30项）",
        {
            "folder_id": {"type": "string", "minLength": 1, "maxLength": 160},
            "limit": {"type": "integer", "minimum": 1, "maximum": 30},
        },
        actions=("get_group_root_files", "get_group_files_by_folder"),
        family="file",
        keywords=("群文件", "文件列表", "文件夹", "找文件", "有什么文件"),
    ),
    ToolDefinition(
        "search_group_files",
        "按文件名关键词搜索当前群文件（根目录和一级文件夹，最多20项）",
        {
            "keyword": {"type": "string", "minLength": 1, "maxLength": 80},
            "limit": {"type": "integer", "minimum": 1, "maximum": 20},
        },
        required=("keyword",),
        actions=("get_group_root_files", "get_group_files_by_folder"),
        family="file",
        keywords=("搜文件", "搜索文件", "找文件", "有没有那个文件", "文件在哪", "哪个文件"),
    ),
    ToolDefinition(
        "get_group_file_space",
        "读取当前群文件的容量、已用空间和文件数",
        {},
        actions=("get_group_file_system_info",),
        family="file",
        keywords=("群文件空间", "文件容量", "还剩多少空间", "空间满", "文件数量"),
    ),
    ToolDefinition(
        "list_agent_files",
        "列出机器人文件库里可以用 send_file 发送的文件（只返回相对文件名）",
        {
            "keyword": {"type": "string", "minLength": 1, "maxLength": 80},
            "limit": {"type": "integer", "minimum": 1, "maximum": 50},
        },
        family="file",
        keywords=("文件库", "能发什么文件", "可以发的文件", "有哪些文件可以发", "发文件", "发个文件", "资料包"),
    ),
    ToolDefinition(
        "get_group_file_link",
        "获取当前群已知群文件的下载链接",
        {
            "file_id": {"type": "string", "minLength": 1, "maxLength": 160},
            "busid": {"type": "integer", "minimum": 0, "description": "来自文件列表；省略时用 102"},
        },
        required=("file_id",),
        actions=("get_group_file_url",),
        family="file",
        keywords=("文件链接", "下载链接", "下载地址", "群文件链接"),
    ),
    ToolDefinition(
        "mute_member",
        "禁言群成员；duration 单位是秒（10分钟=600，1小时=3600，1天=86400）",
        {
            "user_id": {"type": "integer", "minimum": 1},
            "duration": {"type": "integer", "minimum": 1, "maximum": 2592000},
        },
        required=("user_id", "duration"),
        actions=("set_group_ban",),
        admin=True,
        permission_level=TOOL_PERMISSION_PRIVILEGED,
        family="moderation",
        keywords=("禁言", "闭嘴", "关小黑屋"),
        prerequisites="只知道昵称时先用 find_group_member 拿 user_id",
    ),
    ToolDefinition(
        "unmute_member",
        "解除群成员禁言；白名单开启禁言时自动可用",
        {"user_id": {"type": "integer", "minimum": 1}},
        required=("user_id",),
        actions=("set_group_ban",),
        admin=True,
        permission_level=TOOL_PERMISSION_PRIVILEGED,
        family="moderation",
        keywords=("解除禁言", "解禁", "取消禁言", "放出来", "解开禁言"),
        prerequisites="不确定谁在禁言时先用 list_muted_members",
    ),
    ToolDefinition(
        "recall_message",
        "撤回当前群一条近期消息；撤回他人消息需要机器人是管理员",
        {"message_id": {"type": "integer"}},
        required=("message_id",),
        actions=("delete_msg",),
        admin=True,
        permission_level=TOOL_PERMISSION_PRIVILEGED,
        family="moderation",
        keywords=("撤回", "撤回消息", "撤掉这条", "删掉这条消息", "把这条撤了"),
        prerequisites="message_id 必须来自当前上下文、引用消息或 get_recent_group_messages",
    ),
    ToolDefinition(
        "recall_bot_message",
        "撤回机器人自己 2 分钟内在当前群发的消息；不传 message_id 时撤回最近一条",
        {"message_id": {"type": "integer"}},
        actions=("delete_msg",),
        permission_level=TOOL_PERMISSION_PRIVILEGED,
        family="moderation",
        keywords=("撤回你刚才", "撤回刚才", "你撤回", "把你那条撤了", "撤回你的消息"),
    ),
    ToolDefinition(
        "create_group_announcement",
        "创建群公告；content 写成书面、完整的公告正文，不带角色口癖和 Markdown",
        {
            "content": {"type": "string", "minLength": 1, "maxLength": 1000},
            "pinned": {"type": "boolean", "description": "是否置顶"},
            "confirm_required": {"type": "boolean", "description": "是否需要群成员确认收到"},
            "show_edit_card": {"type": "boolean", "description": "是否引导成员修改群名片"},
        },
        required=("content",),
        actions=("send_group_notice", "_send_group_notice"),
        admin=True,
        permission_level=TOOL_PERMISSION_PRIVILEGED,
        family="notice",
        keywords=(
            "发布公告", "发公告", "创建公告", "写公告", "置顶公告", "贴公告", "出个公告",
            "发群公告", "发个通知", "群通知", "新公告", "notice", "announcement",
        ),
        prerequisites="发布前确认公告内容；重复内容会被拒绝",
    ),
    ToolDefinition(
        "set_essence_message",
        "把当前群消息设为精华消息",
        {"message_id": {"type": "integer"}},
        required=("message_id",),
        actions=("set_essence_msg",),
        admin=True,
        permission_level=TOOL_PERMISSION_PRIVILEGED,
        family="essence",
        keywords=("设为精华", "加精", "设置精华", "加入精华"),
    ),
    ToolDefinition(
        "remove_essence_message",
        "把当前群消息移出精华消息",
        {"message_id": {"type": "integer"}},
        required=("message_id",),
        actions=("delete_essence_msg",),
        admin=True,
        permission_level=TOOL_PERMISSION_PRIVILEGED,
        family="essence",
        keywords=("取消精华", "移出精华", "删除精华", "撤销精华"),
    ),
    ToolDefinition(
        "delete_group_notice",
        "删除当前群的一条群公告",
        {"notice_id": {"type": "string", "minLength": 1, "maxLength": 128}},
        required=("notice_id",),
        actions=("_del_group_notice",),
        admin=True,
        permission_level=TOOL_PERMISSION_PRIVILEGED,
        family="notice",
        keywords=("删除公告", "删公告", "移除公告", "撤掉公告", "删群公告", "撤公告"),
        prerequisites="先用 list_group_notices 找到 notice_id",
    ),
    ToolDefinition(
        "set_group_card",
        "修改当前群某成员的群名片",
        {
            "user_id": {"type": "integer", "minimum": 1},
            "card": {"type": "string", "maxLength": 80},
        },
        required=("user_id", "card"),
        actions=("set_group_card",),
        admin=True,
        permission_level=TOOL_PERMISSION_PRIVILEGED,
        family="member",
        keywords=("改群名片", "修改群名片", "设置群名片", "改名片"),
    ),
    ToolDefinition(
        "set_special_title",
        "设置当前群成员的专属头衔；机器人需要群主权限",
        {
            "user_id": {"type": "integer", "minimum": 1},
            "special_title": {"type": "string", "maxLength": 80},
        },
        required=("user_id", "special_title"),
        actions=("set_group_special_title",),
        admin=True,
        owner_only=True,
        permission_level=TOOL_PERMISSION_PRIVILEGED,
        family="member",
        keywords=("专属头衔", "设置头衔", "改头衔"),
    ),
    ToolDefinition(
        "set_group_name",
        "修改当前群名称",
        {"group_name": {"type": "string", "minLength": 1, "maxLength": 100}},
        required=("group_name",),
        actions=("set_group_name",),
        admin=True,
        permission_level=TOOL_PERMISSION_PRIVILEGED,
        family="group",
        keywords=("改群名", "修改群名", "设置群名", "群名称改成"),
    ),
    ToolDefinition(
        "create_group_folder",
        "在当前群文件中创建文件夹",
        {"name": {"type": "string", "minLength": 1, "maxLength": 120}},
        required=("name",),
        actions=("create_group_file_folder",),
        admin=True,
        permission_level=TOOL_PERMISSION_PRIVILEGED,
        family="file",
        keywords=("创建群文件夹", "新建群文件夹", "新建文件夹"),
    ),
    ToolDefinition(
        "kick_member",
        "把当前群成员移出群聊；高风险操作",
        {
            "user_id": {"type": "integer", "minimum": 1},
            "reject_add_request": {"type": "boolean"},
        },
        required=("user_id",),
        actions=("set_group_kick",),
        admin=True,
        permission_level=TOOL_PERMISSION_CRITICAL,
        family="moderation",
        keywords=("踢出群", "踢出去", "移出群", "踢掉", "踢人"),
        discoverable=False,
        intent_keywords=("踢", "移出"),
    ),
    ToolDefinition(
        "set_whole_group_mute",
        "开启或关闭当前群全员禁言；高风险操作",
        {"enable": {"type": "boolean"}},
        required=("enable",),
        actions=("set_group_whole_ban",),
        admin=True,
        permission_level=TOOL_PERMISSION_CRITICAL,
        family="moderation",
        keywords=("全员禁言", "解除全员禁言", "关闭全员禁言"),
        discoverable=False,
        intent_keywords=("全员禁言",),
    ),
    ToolDefinition(
        "set_group_admin",
        "设置或取消当前群管理员；仅机器人为群主时可执行，高风险操作",
        {
            "user_id": {"type": "integer", "minimum": 1},
            "enable": {"type": "boolean"},
        },
        required=("user_id", "enable"),
        actions=("set_group_admin",),
        admin=True,
        owner_only=True,
        permission_level=TOOL_PERMISSION_CRITICAL,
        family="moderation",
        keywords=("设为管理员", "设置管理员", "取消管理员", "撤销管理员"),
        discoverable=False,
        intent_keywords=("管理员",),
    ),
    ToolDefinition(
        "delete_group_file",
        "删除当前群文件；高风险操作",
        {
            "file_id": {"type": "string", "minLength": 1, "maxLength": 160},
            "busid": {"type": "integer", "minimum": 0},
        },
        required=("file_id", "busid"),
        actions=("delete_group_file",),
        admin=True,
        permission_level=TOOL_PERMISSION_CRITICAL,
        family="file",
        keywords=("删除群文件", "删群文件", "删除这个文件"),
        discoverable=False,
        intent_keywords=("删",),
    ),
    ToolDefinition(
        "move_group_file",
        "移动当前群文件到指定目录；高风险操作",
        {
            "file_id": {"type": "string", "minLength": 1, "maxLength": 160},
            "target_dir": {"type": "string", "minLength": 1, "maxLength": 160},
        },
        required=("file_id", "target_dir"),
        actions=("move_group_file",),
        admin=True,
        permission_level=TOOL_PERMISSION_CRITICAL,
        family="file",
        keywords=("移动群文件", "把文件移到", "移动这个文件"),
        discoverable=False,
        intent_keywords=("移动", "移到", "挪到"),
    ),
    ToolDefinition(
        "rename_group_file",
        "重命名当前群文件；高风险操作",
        {
            "file_id": {"type": "string", "minLength": 1, "maxLength": 160},
            "current_parent_directory": {"type": "string", "maxLength": 160},
            "new_name": {"type": "string", "minLength": 1, "maxLength": 160},
        },
        required=("file_id", "current_parent_directory", "new_name"),
        actions=("rename_group_file",),
        admin=True,
        permission_level=TOOL_PERMISSION_CRITICAL,
        family="file",
        keywords=("重命名群文件", "群文件改名", "重命名这个文件"),
        discoverable=False,
        intent_keywords=("重命名", "改名"),
    ),
    ToolDefinition(
        "delete_group_folder",
        "删除当前群文件夹；高风险操作",
        {"folder_id": {"type": "string", "minLength": 1, "maxLength": 160}},
        required=("folder_id",),
        actions=("delete_group_folder",),
        admin=True,
        permission_level=TOOL_PERMISSION_CRITICAL,
        family="file",
        keywords=("删除群文件夹", "删群文件夹", "删除这个文件夹"),
        discoverable=False,
        intent_keywords=("删",),
    ),
    ToolDefinition(
        "run_python",
        "在本群的代码沙箱里运行一段 Python 3 代码（限时限内存）；可做计算、数据分析、画图（matplotlib 图自动存成 PNG）、生成 Excel/CSV/音乐。返回输出和新产物的 sandbox: 引用",
        {
            "code": {
                "type": "string",
                "minLength": 1,
                "maxLength": 20000,
                "description": "完整可运行的 Python 代码；最后一行表达式的值会自动显示。文件写到当前目录，工作区在同群的多次运行之间保留",
            },
            "purpose": {"type": "string", "maxLength": 80, "description": "一句话说明这段代码要做什么，会记进运行历史"},
            "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 90, "description": "省略用管理员设置的默认时限"},
        },
        required=("code",),
        permission_level=TOOL_PERMISSION_STATE_WRITE,
        family="sandbox",
        keywords=("运行代码", "跑代码", "跑一下", "执行代码", "python", "Python", "算一下", "计算", "画图", "绘图", "图表", "统计", "数据分析", "表格", "excel", "Excel", "生成文件", "作曲", "写首歌", "生成音乐", "旋律", "midi", "MIDI", "二维码", "词云", "沙箱", "虚拟机"),
        prerequisites="预装 numpy/pandas/scipy/matplotlib/seaborn/sympy/networkx/pillow/openpyxl/mido/jieba/wordcloud/qrcode 和 yawnkit（music/charts/files）；联网权限见 sandbox_info 的 network",
    ),
    ToolDefinition(
        "run_shell",
        "在本群的代码沙箱里用 bash 运行终端命令（与 run_python 共用工作区和联网权限）；适合 ls/cat/head/tail/grep/find/wc/sort/uniq/jq/unzip 查看和整理文件，也能 python3 xxx.py 跑脚本。返回输出和新产物的 sandbox: 引用",
        {
            "command": {
                "type": "string",
                "minLength": 1,
                "maxLength": 20000,
                "description": "bash 命令或多行脚本；每次都从工作区根目录开始（cd 只在本次有效），开了 pipefail",
            },
            "purpose": {"type": "string", "maxLength": 80, "description": "一句话说明这条命令要做什么，会记进运行历史"},
            "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 90, "description": "省略用管理员设置的默认时限"},
        },
        required=("command",),
        permission_level=TOOL_PERMISSION_STATE_WRITE,
        family="sandbox",
        keywords=("终端", "命令行", "shell", "bash", "grep", "cat", "ls", "查找文件", "解压", "看看文件", "统计行数", "jq"),
        prerequisites="联网权限见 sandbox_info 的 network，没有 sudo",
    ),
    ToolDefinition(
        "list_sandbox_files",
        "列出本群代码沙箱工作区里的文件（含之前运行生成的产物）",
        {
            "prefix": {"type": "string", "maxLength": 200, "description": "只列出这个目录/前缀下的文件"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 50},
        },
        family="sandbox",
        keywords=("沙箱文件", "生成了什么", "上次的图", "之前的文件", "工作区"),
    ),
    ToolDefinition(
        "read_sandbox_file",
        "读取本群代码沙箱里文本/表格类文件的内容（图片音频只返回元信息）",
        {
            "path": {"type": "string", "minLength": 1, "maxLength": 512, "description": "工作区相对路径或 sandbox: 引用"},
            "max_chars": {"type": "integer", "minimum": 200, "maximum": 6000},
        },
        required=("path",),
        family="sandbox",
        keywords=("看看文件内容", "读一下结果", "打开文件"),
    ),
    ToolDefinition(
        "delete_sandbox_file",
        "删除本群代码沙箱里的一个文件或空目录",
        {"path": {"type": "string", "minLength": 1, "maxLength": 512, "description": "工作区相对路径或 sandbox: 引用"}},
        required=("path",),
        permission_level=TOOL_PERMISSION_STATE_WRITE,
        family="sandbox",
        keywords=("删掉沙箱文件", "清理沙箱", "删除生成的文件"),
    ),
    ToolDefinition(
        "sandbox_info",
        "查看代码沙箱的运行状态、联网权限、预装库、时限与本群和本人今日剩余次数",
        {},
        family="sandbox",
        keywords=("沙箱状态", "能跑代码吗", "装了什么库", "还能跑几次"),
    ),
    ToolDefinition(
        "import_attachments",
        "把群成员发的图片/文件/语音/视频放进本群内置电脑（沙箱工作区 inbox/），返回每个附件的路径，之后用 run_python/run_shell 处理",
        {
            "ids": {
                "type": "array",
                "items": {"type": "string", "minLength": 1, "maxLength": 32},
                "maxItems": 20,
                "description": '附件 id：本条消息的媒体序号（"1"、"2"…）或 list_chat_attachments 返回的 id；省略=本条消息的全部附件，本条没有时取发起人最近发的那条',
            },
        },
        permission_level=TOOL_PERMISSION_STATE_WRITE,
        family="sandbox",
        keywords=("附件", "这张图", "这个文件", "这段语音", "处理图片", "处理文件", "分析表格", "放进电脑", "传进沙箱", "导入文件", "inbox"),
        prerequisites="附件可能已经自动入箱：先看 sandbox_inbox 提示或 list_chat_attachments 的 in_workspace，已经在的不用再导入",
    ),
    ToolDefinition(
        "list_chat_attachments",
        "列出本条消息和群里最近一段时间成员发过的图片/文件/语音/视频（id、类型、文件名、谁发的、是否已在内置电脑里）",
        {
            "mine_only": {"type": "boolean", "description": "只看发起人自己发的附件"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 30},
        },
        family="sandbox",
        keywords=("刚才的文件", "刚发的图", "之前发的", "最近的附件", "群里发的文件", "哪个文件"),
    ),
    ToolDefinition(
        "import_group_file",
        "把当前群「群文件」里的一个文件下载进本群内置电脑（沙箱工作区 inbox/），用于分析群文件里的表格、文本、压缩包等",
        {
            "file_id": {"type": "string", "minLength": 1, "maxLength": 160, "description": "search_group_files 返回的 file_id"},
            "name": {"type": "string", "minLength": 1, "maxLength": 160, "description": "文件名（带后缀），决定工作区里的文件名"},
            "busid": {"type": "integer", "minimum": 0},
        },
        required=("file_id",),
        actions=("get_group_file_url",),
        permission_level=TOOL_PERMISSION_STATE_WRITE,
        family="sandbox",
        keywords=("群文件", "分析群文件", "下载群文件", "群文件里的表格"),
        prerequisites="先用 search_group_files 拿到 file_id 和文件名",
    ),
    ToolDefinition(
        "web_search",
        "联网搜索（DeepSeek 官方搜索）：查最新消息、实时信息和你不确定的事实，返回带编号(ref)的结果：标题、网站、日期、摘要、可信度和链接",
        {
            "query": {
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "description": '几个核心关键词（不是整句话），连同运算符不超过128字；可直接写 site:域名、-site:域名、"精确短语"',
            },
            "count": {"type": "integer", "minimum": 1, "maximum": 50, "description": "结果条数；省略用管理员设置的默认值（通常5条）"},
            "site": {"type": "string", "maxLength": 80, "description": "只搜这个网站，例如 bilibili.com"},
            "exclude_sites": {
                "type": "array",
                "items": {"type": "string", "minLength": 1, "maxLength": 80},
                "maxItems": 5,
                "description": "排除这些网站",
            },
            "lang": {"type": "string", "enum": ["zh", "en", "ja", "ko", "fr", "de", "es", "ru"], "description": "结果语言"},
            "after": {"type": "string", "maxLength": 10, "description": "只要这天之后的结果，YYYY-MM-DD；问最新消息时用"},
            "before": {"type": "string", "maxLength": 10, "description": "只要这天之前的结果，YYYY-MM-DD"},
            "include_content": {"type": "boolean", "description": "连同每条结果的整页正文一起返回（很长，管理员可能没开放）；通常用 web_fetch 打开单条更好"},
        },
        required=("query",),
        family="web",
        keywords=("搜一下", "搜索", "上网查", "联网", "网上", "查一下", "百度", "谷歌", "最新", "新闻", "现在", "今天", "价格", "天气", "比分", "汇率", "股价", "发布", "官网", "资料", "出处", "来源"),
        prerequisites="query 写关键词不写整句；时效性问题加 after；先看 summary，需要细节再 web_fetch",
    ),
    ToolDefinition(
        "web_fetch",
        "打开一个网页读正文（DeepSeek 官方抓取，返回清理后的 Markdown 文字）；用 web_search 的 ref（如 w1）或完整网址，长文可用 offset 分段续读",
        {
            "target": {
                "type": "string",
                "minLength": 1,
                "maxLength": 2048,
                "description": "web_search 返回的 ref（如 w1），或成员给的完整 http(s) 网址",
            },
            "offset": {"type": "integer", "minimum": 0, "maximum": 2000000, "description": "从第几个字开始读；上次结果里的 next_offset"},
            "max_chars": {"type": "integer", "minimum": 500, "maximum": 20000, "description": "这次最多读多少字；省略用管理员设置的上限"},
        },
        required=("target",),
        family="web",
        keywords=("打开网页", "打开链接", "看看这个链接", "这个网址", "网页内容", "读一下文章", "原文", "全文", "链接里"),
        prerequisites="ref 只在同一轮有效；成员发来的链接直接填网址",
    ),
    ToolDefinition(
        "web_search_info",
        "查看网页搜索是否可用、本群/本人今日剩余次数和支持的搜索写法",
        {},
        family="web",
        keywords=("能联网吗", "能上网吗", "搜索次数", "还能搜几次", "联网搜索"),
    ),
    ToolDefinition(
        "send_file",
        "把机器人文件库里的文件、代码沙箱产物（sandbox: 引用）或白名单域名的链接上传到当前群文件",
        {
            "file": {
                "type": "string",
                "minLength": 1,
                "maxLength": 2048,
                "description": "list_agent_files 返回的相对文件名、run_python 返回的 sandbox:<路径>，或白名单域名 URL",
            },
            "name": {"type": "string", "minLength": 1, "maxLength": 128, "description": "群文件里显示的文件名"},
            "folder_id": {"type": "string", "minLength": 1, "maxLength": 160, "description": "上传到哪个群文件夹；省略为根目录"},
        },
        required=("file", "name"),
        actions=("upload_group_file",),
        permission_level=TOOL_PERMISSION_PRIVILEGED,
        family="file",
        keywords=("发文件", "发送文件", "上传文件", "传文件", "发个文件", "传到群文件"),
        prerequisites="先用 list_agent_files 拿到真实文件名，不要猜路径",
    ),
    ToolDefinition(
        "schedule_task",
        "设一个定时任务：到点唤醒你执行一段任务（mode=agent，可查资料、跑代码、发图），或直接在群里发一句提醒（mode=notify）。支持单次、N 分钟后、固定间隔、每天/每周/每月的几个钟点、每年某天和 cron；可加起止时间、只在某时段触发、跳过日期、总次数",
        _SCHEDULE_FIELDS
        | {
            "dry_run": {"type": "boolean", "description": "true 时只校验并返回接下来几次触发时间，不真正创建；时间不确定时先预览给成员确认"},
            "deliver_to": {"type": "string", "enum": ["group", "private"], "description": "group 到点在本群（默认）；private 到点私聊提醒他本人（“到时候私聊叫我”），会进他的私聊提醒，私聊里也能查改"},
        },
        required=("instruction", "kind"),
        permission_level=TOOL_PERMISSION_STATE_WRITE,
        family="schedule",
        keywords=("定时", "定时任务", "提醒我", "叫我", "到点", "闹钟", "每天", "每周", "每月", "每年", "几点", "分钟后", "小时后", "明天", "早上", "晚上", "循环", "周期", "倒计时", "cron", "日程", "打卡提醒", "生日", "提醒大家", "提醒所有人", "@全体"),
        prerequisites="时间一律按北京时间；at 写 YYYY-MM-DD HH:MM（看实时状态里的 clock 换算“明天/下周”），只写 HH:MM 表示下一次到这个钟点",
    ),
    ToolDefinition(
        "list_scheduled_tasks",
        "查看本群的定时任务（谁设的、在哪设的、规则、下次触发、已运行次数、上次结果）；scope=mine 时还会列出调用者在本群让你设的私聊提醒（编号 p…）",
        {
            "scope": {"type": "string", "enum": ["mine", "group"], "description": "mine 只看调用者自己设的（默认），group 看全群"},
            "include_finished": {"type": "boolean", "description": "是否包括已完成/已取消的任务"},
            "task_id": {"type": "integer", "minimum": 1, "description": "只看这一个任务（含接下来几次触发时间和最近运行记录）"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 50},
        },
        family="schedule",
        keywords=("我的提醒", "有哪些提醒", "定时任务列表", "查看定时", "设了什么", "下次提醒", "提醒还在吗"),
    ),
    ToolDefinition(
        "update_scheduled_task",
        "修改、暂停或恢复一个定时任务（只能改调用者自己设的；群主/管理员可以改任何人的）。改时间时传 kind 和对应字段，整条规则会被替换",
        {
            "task_id": {"type": "integer", "minimum": 1},
            "ref": {"type": "string", "maxLength": 12, "description": "改他在本群设的私聊提醒时用编号 p…（list_scheduled_tasks 的 private_reminders_set_here）"},
            "action": {"type": "string", "enum": ["edit", "pause", "resume"], "description": "edit 修改内容/规则（默认）；pause 暂停；resume 恢复"},
        }
        | {key: value for key, value in _SCHEDULE_FIELDS.items() if key != "kind"}
        | {"kind": {**_SCHEDULE_FIELDS["kind"], "description": "要改时间规则时才传；不传则保留原规则"}},
        permission_level=TOOL_PERMISSION_STATE_WRITE,
        family="schedule",
        keywords=("改提醒", "改成", "推迟提醒", "暂停提醒", "恢复提醒", "修改定时", "换个时间"),
        prerequisites="先用 list_scheduled_tasks 拿到 task_id",
    ),
    ToolDefinition(
        "cancel_scheduled_task",
        "取消定时任务（只能取消调用者自己设的；群主/管理员可以取消任何人的）。all_mine=true 取消调用者在本群的全部任务",
        {
            "task_id": {"type": "integer", "minimum": 1},
            "ref": {"type": "string", "maxLength": 12, "description": "取消他在本群设的私聊提醒时用编号 p…"},
            "all_mine": {"type": "boolean"},
        },
        permission_level=TOOL_PERMISSION_STATE_WRITE,
        family="schedule",
        keywords=("取消提醒", "不用提醒了", "删掉提醒", "取消定时", "别提醒了", "停掉"),
        prerequisites="先用 list_scheduled_tasks 拿到 task_id",
    ),
)

NATIVE_FILE_PROPOSAL_TOOL = ToolDefinition(
    "computer_do",
    "为本轮明确指定的收件箱文件起草一项原虚拟电脑处理提案。只生成预览，不执行。"
    "参数 args 必须带本轮规定的 path；CSV 转表格用 doc.csv_to_xlsx，"
    "XLSX 第一张表转 CSV 用 doc.xlsx_to_csv，作图用 data.chart，"
    "PDF 选页另存用 pdf.extract_pages，图片去元数据用 image.strip_exif。"
    "作图可另外指定 kind、x、y（列名数组）、title。需请成员回复预览确认。",
    {
        "capability": {
            "type": "string",
            "enum": [
                "doc.csv_to_xlsx", "data.chart", "doc.xlsx_to_csv", "pdf.extract_pages",
                "image.strip_exif",
            ],
        },
        "args": {"type": "object", "description": "原 QQ 能力参数，必须使用给定工作区路径"},
    },
    required=("capability", "args"),
    permission_level=TOOL_PERMISSION_STATE_WRITE,
    family="sandbox",
    discoverable=False,
)
NATIVE_PROPOSAL_TOOLS = (NATIVE_FILE_PROPOSAL_TOOL,)
TOOL_BY_NAME = {
    item.name: item for item in (*TOOL_DEFINITIONS, *NATIVE_PROPOSAL_TOOLS)
}
NATIVE_PROPOSAL_TOOL_NAMES = frozenset(item.name for item in NATIVE_PROPOSAL_TOOLS)
ADMIN_TOOLS = frozenset(item.name for item in TOOL_DEFINITIONS if item.admin)
PRIVILEGED_TOOLS = frozenset(
    item.name
    for item in TOOL_DEFINITIONS
    if item.permission_level == TOOL_PERMISSION_PRIVILEGED
)
CRITICAL_TOOLS = frozenset(
    item.name
    for item in TOOL_DEFINITIONS
    if item.permission_level == TOOL_PERMISSION_CRITICAL
)
CONTROLLED_TOOLS = PRIVILEGED_TOOLS | CRITICAL_TOOLS
# 白名单别名：开启左侧任一工具即视为允许该工具（解除禁言随禁言开放）。
ALLOWLIST_ALIASES: dict[str, tuple[str, ...]] = {
    "unmute_member": ("mute_member",),
    "recall_bot_message": ("recall_message",),
}


def allowlist_covers(name: str, allowlist: set[str] | frozenset[str] | None) -> bool:
    """群级白名单是否允许 ``name``；None 表示调用方不做白名单过滤。"""

    if allowlist is None:
        return True
    if name in allowlist:
        return True
    return any(alias in allowlist for alias in ALLOWLIST_ALIASES.get(name, ()))


def tool_argument_summary(definition: ToolDefinition) -> dict[str, list[str]]:
    """紧凑参数说明：必填/可选参数名带类型，随 discover_tools 返回给模型。"""

    def _render(key: str) -> str:
        schema = definition.properties.get(key) or {}
        kind = str(schema.get("type") or "any")
        enum = schema.get("enum")
        if enum:
            kind = "|".join(str(item) for item in enum)
        return f"{key}:{kind}"

    required = [_render(key) for key in definition.required]
    optional = [
        _render(key) for key in definition.properties if key not in definition.required
    ]
    summary: dict[str, list[str]] = {}
    if required:
        summary["required"] = required
    if optional:
        summary["optional"] = optional
    return summary
MESSAGE_SEND_TOOLS = frozenset({"send_message", "send_forward"})
CORE_DIALOGUE_TOOL_NAMES = frozenset(
    item.name for item in TOOL_DEFINITIONS if item.core
)

__all__ = [
    "ADMIN_TOOLS",
    "ALLOWLIST_ALIASES",
    "CONTROLLED_TOOLS",
    "CORE_DIALOGUE_TOOL_NAMES",
    "CRITICAL_TOOLS",
    "MESSAGE_SEGMENT_FIELDS",
    "MESSAGE_SEGMENT_SCHEMA",
    "MESSAGE_SEND_TOOLS",
    "PRIVILEGED_TOOLS",
    "TOOL_BY_NAME",
    "TOOL_DEFINITIONS",
    "TOOL_PERMISSION_CRITICAL",
    "TOOL_PERMISSION_MESSAGE_SEND",
    "TOOL_PERMISSION_PRIVILEGED",
    "TOOL_PERMISSION_RANK",
    "TOOL_PERMISSION_READ",
    "TOOL_PERMISSION_STATE_WRITE",
    "ToolDefinition",
    "allowlist_covers",
    "tool_argument_summary",
]
