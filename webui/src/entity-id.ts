/** 内部群和用户编号用有符号 BIGINT 存储，全程以字符串传输。 */
export function isEntityId(value: string): boolean {
  if (!/^-?\d{1,19}$/.test(value)) return false;
  const id = BigInt(value);
  return id !== 0n && id >= -(2n ** 63n) && id < 2n ** 63n;
}

export function parseGroupIds(text: string) {
  const ids = new Set<string>();
  const invalid: string[] = [];
  for (const raw of text.split(/[\s,，、;；]+/)) {
    if (!raw) continue;
    if (isEntityId(raw)) ids.add(BigInt(raw).toString());
    else invalid.push(raw);
  }
  return { ids: [...ids], invalid };
}
