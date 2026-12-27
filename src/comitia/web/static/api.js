export const TOKEN = new URLSearchParams(location.search).get("token") || "";

export async function api(method, path, body) {
  const response = await fetch(path, {
    method,
    headers: {
      "X-Comitia-Token": TOKEN,
      ...(body === undefined ? {} : { "Content-Type": "application/json" }),
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const payload = await response.json().catch(() => ({}));
  if (response.status === 401) {
    throw Object.assign(new Error(
      "This page's access token is no longer valid. comitia was most likely restarted: " +
        "open the address it printed most recently.",
    ), {status:response.status});
  }
  if (!response.ok) {
    const error = new Error(payload.error || `${method} ${path} failed (${response.status})`);
    throw Object.assign(error, {status:response.status});
  }
  return payload;
}
