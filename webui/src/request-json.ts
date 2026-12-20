/** A revision of zero is a real version for new user records. */
export function json(method: string, body?: unknown, revision?: number): RequestInit {
  const init: RequestInit = { method };
  if (body !== undefined) init.body = JSON.stringify(body);
  if (revision !== undefined) init.headers = { "If-Match": String(revision) };
  return init;
}
