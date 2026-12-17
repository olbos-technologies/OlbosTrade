/** Read-only verification of the unavailable stream; never controls gateway sessions. */
import { useEffect, useState } from "react";

type StreamStatus = "checking" | "unavailable" | "unverified";

export function useIbkrLiveControl() {
  const [status, setStatus] = useState<StreamStatus>("checking");

  useEffect(() => {
    let active = true;
    const controller = new AbortController();

    async function fetchStatus() {
      try {
        const response = await fetch("/api/ibkr/live/status", { signal: controller.signal });
        if (!response.ok) throw new Error("Stream status unavailable");
        const data = await response.json();
        // Only the reviewed offline contract is recognized. Legacy fields,
        // malformed responses or an unexpected available stream fail closed.
        const verified = data?.available === false
          && data?.data_source === "unavailable"
          && data?.gateway_session_managed === false;
        if (active) setStatus(verified ? "unavailable" : "unverified");
      } catch {
        if (active) setStatus("unverified");
      }
    }

    void fetchStatus();
    return () => {
      active = false;
      controller.abort();
    };
  }, []);

  return { status };
}
