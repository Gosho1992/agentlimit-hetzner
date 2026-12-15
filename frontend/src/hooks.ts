import { useEffect, useRef } from "react";

export type StreamHandler = (event: string, data: Record<string, unknown>) => void;

const EVENT_TYPES = [
  "state",
  "usage",
  "intervention",
  "exec",
  "inference",
  "terminated",
  "containment",
  "governor_error",
];

export function useSessionStream(id: string | null, onEvent: StreamHandler): void {
  const handlerRef = useRef(onEvent);
  handlerRef.current = onEvent;

  useEffect(() => {
    if (!id) return;
    const source = new EventSource(`/api/sessions/${id}/events`);
    const listeners: Array<[string, (e: MessageEvent) => void]> = EVENT_TYPES.map(
      (type) => {
        const listener = (e: MessageEvent) => {
          try {
            handlerRef.current(type, JSON.parse(e.data));
          } catch {
            /* ignore malformed frames */
          }
        };
        source.addEventListener(type, listener);
        return [type, listener];
      }
    );
    return () => {
      listeners.forEach(([type, listener]) => source.removeEventListener(type, listener));
      source.close();
    };
  }, [id]);
}
