import { useCallback, useEffect, useState } from "react";
import type { ChatClient, ModelOption } from "../api/chatClient";

const STORAGE_KEY = "support-chat:model";

function readSaved(): string | null {
  try {
    return window.localStorage.getItem(STORAGE_KEY);
  } catch {
    return null; // storage blocked (private mode, sandboxed iframe)
  }
}

function save(id: string) {
  try {
    window.localStorage.setItem(STORAGE_KEY, id);
  } catch {
    // Not remembered across reloads, but still used for this session.
  }
}

/**
 * The model to send with: the saved choice if the server still offers it, else the server's
 * default, else the first available model. A stale saved id (key removed, LLM_MODELS changed)
 * must never be sent, or every message would fail with MODEL_NOT_AVAILABLE.
 */
export function pickModel(models: ModelOption[], saved: string | null): string | undefined {
  const available = models.filter((m) => m.available);
  return (
    available.find((m) => m.id === saved)?.id ??
    available.find((m) => m.isDefault)?.id ??
    available[0]?.id
  );
}

/**
 * The model picker's state. If the list fails to load, `models` stays empty: the picker hides and
 * messages go without a model, so the server uses its default. Sending never waits on this.
 */
export function useModels(client: ChatClient) {
  const [models, setModels] = useState<ModelOption[]>([]);
  const [selected, setSelected] = useState<string | undefined>(undefined);

  useEffect(() => {
    let cancelled = false;
    client
      .listModels()
      .then((list) => {
        if (cancelled) return;
        setModels(list);
        setSelected(pickModel(list, readSaved()));
      })
      .catch(() => {}); // the picker stays hidden; the server default applies
    return () => {
      cancelled = true;
    };
  }, [client]);

  const select = useCallback(
    (id: string) => {
      if (!models.some((m) => m.id === id && m.available)) return;
      setSelected(id);
      save(id);
    },
    [models],
  );

  return { models, selectedModel: selected, selectModel: select };
}
