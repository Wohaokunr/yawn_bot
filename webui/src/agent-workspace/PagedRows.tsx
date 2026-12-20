import { Pagination } from "antd";
import { useCallback, useState } from "react";
import { useAgentPhone } from "./AgentSheet";

/** 记住首行位置，横竖屏切换时按新的每页条数换算页码。 */
export function useAgentPage(phoneSize = 5, desktopSize = 20) {
  const phone = useAgentPhone();
  const pageSize = phone ? phoneSize : desktopSize;
  const [offset, setOffset] = useState(0);
  const setPage = useCallback((page: number) => setOffset((page - 1) * pageSize), [pageSize]);
  return { phone, pageSize, page: Math.floor(offset / pageSize) + 1, setPage };
}

/** 已经一次性返回的记录按屏幕分批阅读。 */
export function PagedRows<T>({ rows, children, phoneSize, desktopSize }: {
  phoneSize?: number;
  desktopSize?: number;
  rows: T[];
  children: (page: T[]) => React.ReactNode;
}): React.JSX.Element {
  const { pageSize: size, page, setPage } = useAgentPage(phoneSize, desktopSize);
  const current = Math.min(page, Math.ceil(rows.length / size) || 1);
  const start = (current - 1) * size;
  return <>
    {children(rows.slice(start, start + size))}
    {rows.length > size && <Pagination className="agent-pager" simple={{ readOnly: true }}
      current={current} total={rows.length} pageSize={size} showSizeChanger={false} onChange={setPage} />}
  </>;
}
