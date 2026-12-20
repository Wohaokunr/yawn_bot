import { SearchOutlined } from "@ant-design/icons";
import { Empty, Input, Skeleton, Typography } from "antd";
import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import { QueryErrorAlert, useApiQuery } from "../shared";
import { sandboxApi } from "./sandbox-api";
import { updateSearchParams } from "./sandbox-meta";

export function KitLibrary() {
  const [params, setParams] = useSearchParams();
  const [query, setQuery] = useState("");
  const catalog = useApiQuery({ queryKey: ["computer-kits"], fetcher: sandboxApi.kits });
  if (catalog.error) return <QueryErrorAlert error={catalog.error} onRetry={catalog.reload} />;
  if (!catalog.data) return <Skeleton active />;

  const packs = catalog.data;
  const term = query.trim().toLowerCase();
  const selected = params.get("sandbox.pack");
  const matching = packs.map((pack) => ({
    ...pack,
    capabilities: pack.capabilities.filter((cap) =>
      [cap.name, cap.does, cap.args, pack.title].some((value) => value.toLowerCase().includes(term))),
  })).filter((pack) => pack.capabilities.length);
  const active = matching.find(({ pack }) => pack === selected) ?? matching[0];
  const count = matching.reduce((total, pack) => total + pack.capabilities.length, 0);
  return <section className="vm-kits" aria-label="能力目录">
    <div className="vm-kits-head">
      <div>
        <h3>能力目录 <small aria-live="polite">{matching.length} 个包 · {count} 项</small></h3>
        <p>从 Agent 工具定义读取。实际可用性取决于执行环境、平台和授权。</p>
      </div>
      <Input allowClear prefix={<SearchOutlined />} placeholder="查找功能或参数，如「合并」「width」"
        aria-label="搜索能力目录" value={query} onChange={(event) => setQuery(event.target.value)} />
    </div>
    {active ? <div className="vm-kit-browser">
      <div className="vm-kit-list" role="group" aria-label="选择能力包">
        {matching.map(({ pack, title, capabilities }) => (
          <button key={pack} type="button" aria-pressed={active.pack === pack}
            onClick={() => setParams(updateSearchParams(params, { "sandbox.pack": pack }), { replace: true })}>
            {title}<span>{capabilities.length}</span>
          </button>
        ))}
      </div>
      <div className="vm-kit-content" key={active.pack}>
        <h4>{active.title} <code>/{active.pack}</code></h4>
        <p>{active.note ?? active.what}</p>
        {active.capabilities.map((cap) => (
          <details key={cap.name}>
            <summary><code>{cap.name}</code><span>{cap.does}</span></summary>
            <div>
              <Typography.Text copyable={{ text: cap.name, tooltips: ["复制能力名", "已复制"] }}>
                {cap.name} · {cap.args}
              </Typography.Text>
              <p>必填参数　{cap.required.join("、") || "无"}</p>
              {Object.entries(cap.notes).map(([key, note]) =>
                <p key={key}><code>{key}</code>　{note}</p>)}
            </div>
          </details>
        ))}
      </div>
    </div> : <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="没有匹配的能力，试试更短的关键词" />}
  </section>;
}
