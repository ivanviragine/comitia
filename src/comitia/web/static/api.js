export const TOKEN = new URLSearchParams(location.search).get("token") || "";

// Only initial page data has this deadline. Starting a run, saving a recipe
// and other submissions can still commit after the browser stops waiting.
export async function loadPage(method, path, body) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 15_000);
  try {
    return await api(method, path, body, controller.signal);
  } catch (error) {
    if (controller.signal.aborted) {
      throw new Error("Loading timed out. Check that Comitia is running and project folders are available locally.");
    }
    throw error;
  } finally {
    clearTimeout(timer);
  }
}

/** The browser only says "Failed to fetch". Say what happened and what to do about it. */
const UNREACHABLE = "Comitia is not responding. If you stopped it, run comitia ui again and open the new address.";

export async function api(method, path, body, signal) {
  const response = await fetch(path, {
    signal,
    method,
    headers: {
      "X-Comitia-Token": TOKEN,
      ...(body === undefined ? {} : { "Content-Type": "application/json" }),
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  }).catch(error => {
    if (signal?.aborted) throw error;
    throw Object.assign(new Error(UNREACHABLE), {offline:true});
  });
  const payload = await response.json().catch(error => {
    if (response.ok) throw error;
    return {};
  });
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
