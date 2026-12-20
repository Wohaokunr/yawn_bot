import {
  KeyOutlined,
  LockOutlined,
  NumberOutlined,
  ArrowRightOutlined,
  SendOutlined,
  TeamOutlined,
  UserOutlined,
} from "@ant-design/icons";
import { Alert, Button, Checkbox, Form, Input, Segmented, Spin, Tooltip, Typography } from "antd";
import { useState } from "react";
import { api } from "./api";
import type { AuthSessionData, LoginOptions } from "./auth-session";
import { isQqNumber, normalizeSetupCode, passwordProblem } from "./me/me-meta";
import { StudioCover } from "./station";
import { ThemeToggle } from "./theme";
import { useApiQuery } from "./shared";
import "./login.css";

const { Text } = Typography;
type LoginMode = "user" | "admin" | "guest" | "telegram";
type UserStep = "login" | "setup";

interface LoginValues {
  credential?: string;
  qq?: string;
  password?: string;
  code?: string;
  confirm?: string;
}

const MODES = {
  user: {
    label: "QQ 账号", icon: <UserOutlined />, channel: "PERSONAL  /  QQ",
    title: "我的空间", intro: "查看个人日程、聊天记忆和你管理的群。",
    note: "还没有密码？在 QQ 私聊里发送 /网页密码 获取设置码。",
    submit: "登录我的空间",
  },
  telegram: {
    label: "Telegram", icon: <SendOutlined />, channel: "PERSONAL  /  TELEGRAM",
    title: "Telegram 空间", intro: "私聊 Bot 发送 /网页登录，输入收到的一次性码。",
    note: "验证码在 5 分钟内有效。此空间只包含当前 Telegram 私聊的数据。",
    submit: "进入 Telegram 空间",
  },
  guest: {
    label: "访客", icon: <TeamOutlined />, channel: "GUEST  /  READ ONLY",
    title: "访客视图", intro: "只读查看获授权群聊的记忆、画像和关系。",
    note: "访问码由管理员签发。管理员停用或更换访问码后，当前会话随即失效。",
    submit: "进入访客视图",
  },
  admin: {
    label: "运维", icon: <KeyOutlined />, channel: "CONTROL ROOM",
    title: "登录管理台", intro: "使用运维 Token 管理已接入的机器人和服务。",
    note: "请使用部署时设置的 WEBUI_ADMIN_TOKEN，并妥善保管。",
    submit: "进入管理台",
  },
};
const modeKeys = Object.keys(MODES) as LoginMode[];

/** 私聊里发的链接带 ?login=qq / ?login=guest：普通用户只看到 QQ 账号和访客，运维入口收成页脚的文字链接。 */
export function operatorOptionHidden(search = window.location.search): boolean {
  const wanted = new URLSearchParams(search).get("login");
  return wanted === "qq" || wanted === "user" || wanted === "guest" || wanted === "telegram";
}

const MODE_KEY = "yawnbot.login.mode";
const REMEMBER_KEY = "yawnbot.login.remember";
const QQ_KEY = "yawnbot.login.qq";

function readStorage(key: string): string | null {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

function writeStorage(key: string, value: string | null): void {
  try {
    if (value === null) window.localStorage.removeItem(key);
    else window.localStorage.setItem(key, value);
  } catch {
    // 隐私模式下写不进去，忽略
  }
}

/** “自动登录”默认勾选；用户取消过就记住取消。 */
export function initialRemember(): boolean {
  return readStorage(REMEMBER_KEY) !== "0";
}

/** 勾了自动登录时记住上次登录的 QQ 号，下次直接填好。 */
export function rememberedQq(): string {
  return readStorage(QQ_KEY) ?? "";
}

/** 默认仍是运维登录；私聊里发的链接带 ?login=qq，或上次用过 QQ 账号，就直接打开 QQ 账号。 */
export function initialLoginMode(search = window.location.search): LoginMode {
  const wanted = new URLSearchParams(search).get("login");
  if (wanted === "qq" || wanted === "user") return "user";
  if (wanted === "guest" || wanted === "telegram" || wanted === "admin") return wanted;
  try {
    const stored = window.localStorage.getItem(MODE_KEY);
    if (stored === "user" || stored === "guest" || stored === "admin") return stored;
  } catch {
    // 隐私模式下读不到偏好，按默认
  }
  return "admin";
}

type LoginProps = { onSuccess: (session: AuthSessionData) => void; notice?: string };

export function Login(props: LoginProps): React.JSX.Element {
  const options = useApiQuery({
    queryKey: ["auth-options"],
    fetcher: (signal) => api<LoginOptions>("/auth/options", { signal }).then((r) => r.data),
  });
  if (options.error) return <div className="center-screen"><Alert type="error" title="未能读取登录方式"
    action={<Button onClick={options.reload}>重试</Button>} /></div>;
  if (!options.data) return <div className="center-screen"><Spin size="large" /></div>;
  return <LoginForm options={options.data} {...props} />;
}

export function LoginForm({ options, onSuccess, notice }: LoginProps & { options: LoginOptions }): React.JSX.Element {
  const available = modeKeys.filter((key) => key === "admin" || options[key]);
  const [wanted] = useState(() => initialLoginMode());
  const [mode, setMode] = useState<LoginMode>(() => available.includes(wanted) ? wanted : available[0]);
  const [step, setStep] = useState<UserStep>("login");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [remember, setRemember] = useState<boolean>(() => initialRemember());
  const [showNotice, setShowNotice] = useState(Boolean(notice));
  const [form] = Form.useForm<LoginValues>();
  const [hideOperator] = useState(() => operatorOptionHidden());
  const showOperatorOption = !hideOperator || mode === "admin";
  const isGuest = mode === "guest";
  const isUser = mode === "user";
  const isSetup = isUser && step === "setup";
  const copy = MODES[mode];
  const tabs = available.filter((key) => key !== "admin" || showOperatorOption);

  const switchMode = (value: string | number) => {
    if (loading) return;
    setMode(value as LoginMode);
    setStep("login");
    setError("");
    form.resetFields();
  };

  const switchStep = (next: UserStep) => {
    setStep(next);
    setError("");
    const qq = form.getFieldValue("qq") as string | undefined;
    form.resetFields();
    if (qq) form.setFieldValue("qq", qq);
  };

  const changeRemember = (checked: boolean) => {
    setRemember(checked);
    writeStorage(REMEMBER_KEY, checked ? "1" : "0");
    if (!checked) writeStorage(QQ_KEY, null);
  };

  const submit = async (values: LoginValues) => {
    setLoading(true);
    setError("");
    try {
      let path = isGuest ? "/auth/guest" : "/auth/login";
      let body: Record<string, string | boolean> = { token: values.credential ?? "" };
      const qq = (values.qq ?? "").trim();
      if (isUser) {
        path = isSetup ? "/auth/user/setup" : "/auth/user";
        body = isSetup
          ? { qq, code: normalizeSetupCode(values.code ?? ""), password: values.password ?? "" }
          : { qq, password: values.password ?? "" };
      }
      if (remember) body.remember = true;
      const { data } = await api<AuthSessionData>(path, { method: "POST", body: JSON.stringify(body) });
      writeStorage(MODE_KEY, mode);
      if (isUser) writeStorage(QQ_KEY, remember ? qq : null);
      onSuccess(data);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : isGuest ? "访客登录失败" : "登录失败");
    } finally {
      setLoading(false);
    }
  };

  return (
    <main className="station-login">
      <StudioCover channel={copy.channel} />
      <section className="login-panel" aria-label="登录 YawnBot">
        <header><span>YAWNBOT &nbsp; / &nbsp; SIGN IN</span><ThemeToggle /></header>
        <div className="login-card">
          <div className="login-head" key={mode}>
            <h1>{isSetup ? "设置密码" : copy.title}</h1>
            <p>{isSetup ? "新密码会替换原密码，并下线其他设备。" : copy.intro}</p>
          </div>
          {tabs.length > 1 && <Segmented
            block className="login-mode-switch" value={mode} disabled={loading} onChange={switchMode}
            aria-label="登录方式"
            options={tabs.map((key) => ({
              value: key, label: <span className="login-mode-label">{MODES[key].icon}{MODES[key].label}</span>,
            }))}
          />}
          {!available.includes(wanted) && operatorOptionHidden() &&
            <Alert type="info" title="该登录方式尚未开放，请选择其他入口。" />}
        {showNotice && notice && !error && (
          <Alert
            type="warning"
            title={notice}
            showIcon
            closable
            onClose={() => setShowNotice(false)}
            className="login-setup-hint"
          />
        )}

        {error && (
          <Alert
            type="error"
            title={error}
            showIcon
            closable
            onClose={() => setError("")}
          />
        )}

        {mode === "telegram" ? (
          <form className="login-telegram" method="post" action="/webui/telegram-space">
            <label htmlFor="code">一次性码</label>
            <Input.Password id="code" name="code" size="large" maxLength={32}
              autoComplete="one-time-code" autoCapitalize="none" placeholder="输入一次性码" prefix={<LockOutlined />} required />
            <Button type="primary" htmlType="submit" size="large" block>{copy.submit}<ArrowRightOutlined /></Button>
            <a href="/webui/telegram-space">已验证过？打开我的空间</a>
          </form>
        ) : <Form
          form={form}
          layout="vertical"
          onFinish={submit}
          requiredMark={false}
          key={`${mode}-${step}`}
          initialValues={isUser ? { qq: rememberedQq() || undefined } : undefined}
        >
          {isUser ? (
            <>
              {isSetup && (
                <Alert
                  className="login-setup-hint"
                  type="info"
                  showIcon
                  title="私聊 Bot 发送 /网页密码 获取 8 位设置码，10 分钟内有效。"
                />
              )}
              <Form.Item
                name="qq"
                label="QQ 号"
                rules={[
                  { required: true, message: "请输入 QQ 号" },
                  { validator: async (_rule, value: string) => { if (value && !isQqNumber(value)) throw new Error("QQ 号格式不对"); } },
                ]}
              >
                <Input autoFocus={!rememberedQq()} inputMode="numeric" autoComplete="username" size="large" prefix={<UserOutlined />} placeholder="你的 QQ 号" maxLength={12} />
              </Form.Item>
              {isSetup && (
                <Form.Item name="code" label="设置码" rules={[{ required: true, message: "请输入私聊里收到的设置码" }]}>
                  <Input autoComplete="one-time-code" size="large" prefix={<NumberOutlined />} placeholder="8 位设置码" maxLength={16} className="login-code-input" />
                </Form.Item>
              )}
              <Form.Item
                name="password"
                label={isSetup ? "新密码" : "密码"}
                extra={isSetup ? "至少 8 位，混用字母、数字、符号里的两种；别用 QQ 号" : undefined}
                rules={[
                  { required: true, message: isSetup ? "请设置新密码" : "请输入密码" },
                  ...(isSetup
                    ? [{ validator: async (_rule: unknown, value: string) => { const problem = value ? passwordProblem(value, form.getFieldValue("qq") as string) : null; if (problem) throw new Error(problem); } }]
                    : []),
                ]}
              >
                <Input.Password autoFocus={!isSetup && Boolean(rememberedQq())} autoComplete={isSetup ? "new-password" : "current-password"} size="large" prefix={<LockOutlined />} placeholder={isSetup ? "设置一个新密码" : "私聊里设的密码"} />
              </Form.Item>
              {isSetup && (
                <Form.Item
                  name="confirm"
                  label="再输一次"
                  dependencies={["password"]}
                  rules={[
                    { required: true, message: "请再输一次新密码" },
                    ({ getFieldValue }) => ({ validator: async (_rule, value: string) => { if (value && value !== getFieldValue("password")) throw new Error("两次输入的不一样"); } }),
                  ]}
                >
                  <Input.Password autoComplete="new-password" size="large" prefix={<LockOutlined />} placeholder="确认新密码" />
                </Form.Item>
              )}
            </>
          ) : (
            <Form.Item
              name="credential"
              label={isGuest ? "访客访问码" : "运维 Token"}
              rules={[{ required: true, message: isGuest ? "请输入访客访问码" : "请输入运维 Token" }]}
            >
              <Input.Password
                autoFocus
                autoComplete="current-password"
                size="large"
                prefix={isGuest ? <TeamOutlined /> : <KeyOutlined />}
                placeholder={isGuest ? "输入访客访问码" : "输入运维 Token"}
              />
            </Form.Item>
          )}
          <div className="login-remember">
            <Checkbox checked={remember} onChange={(event) => changeRemember(event.target.checked)}>
              自动登录
            </Checkbox>
            <Tooltip title="勾选后这台设备一段时间内打开就直接进入，期间每次使用都会顺延；不勾选则关掉浏览器就要重新登录。公共电脑上请不要勾选。">
              <Text type="secondary" className="login-remember-hint">{remember ? options.rememberDays + " 天内免登录" : "关闭浏览器即退出"}</Text>
            </Tooltip>
          </div>
          <Button type="primary" htmlType="submit" size="large" block loading={loading}>
            {isSetup ? "设置密码并登录" : copy.submit}<ArrowRightOutlined />
          </Button>
        </Form>}

        {isUser && (
          <div className="login-user-switch">
            {isSetup
              ? <Button type="link" size="small" onClick={() => switchStep("login")}>已经有密码？直接登录</Button>
              : <Button type="link" size="small" onClick={() => switchStep("setup")}>第一次用 / 忘记密码？用设置码设密码</Button>}
          </div>
        )}

        {!isSetup && <div className="login-mode-note">{copy.note}</div>}
        {!showOperatorOption && (
          <div className="login-operator-link">
            <Button type="link" size="small" onClick={() => switchMode("admin")}>部署这个 Bot 的运维？用 Token 登录</Button>
          </div>
        )}
        </div>
        <footer><span>YawnBot</span><i />{isGuest ? "只读会话" : mode === "telegram" ? "独立私聊会话" : "请在可信设备上登录"}</footer>
      </section>
    </main>
  );
}
