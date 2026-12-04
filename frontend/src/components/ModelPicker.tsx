import type { ModelOption } from "../api/chatClient";
import { ChevronDownIcon } from "./Icons";

interface ModelPickerProps {
  models: ModelOption[];
  value: string | undefined;
  onChange: (id: string) => void;
}

const PROVIDER_NAMES: Record<string, string> = { anthropic: "Anthropic", openai: "OpenAI" };

/** "Claude Sonnet 5.5" → "Sonnet 5.5", for the narrow layout where the prompt has little room. */
const shortLabel = (label: string) => label.replace(/^Claude\s+/, "");

/**
 * A native <select> under a quiet chip: the chip shows only the chosen model, so its width follows
 * that label, while the platform's own menu handles keyboard, screen readers and phones. Models
 * whose provider has no API key on the server are listed but disabled.
 */
export function ModelPicker({ models, value, onChange }: ModelPickerProps) {
  const current = models.find((m) => m.id === value);
  if (!current) return null;

  const providers = [...new Set(models.map((m) => m.provider))];

  return (
    <div className="model-picker" title="Choose the AI model for your next message">
      <span className="model-picker__chip" aria-hidden="true">
        <span className="model-picker__label model-picker__label--full">{current.label}</span>
        <span className="model-picker__label model-picker__label--short">{shortLabel(current.label)}</span>
        <ChevronDownIcon />
      </span>
      <select
        className="model-picker__select"
        aria-label="AI model"
        value={current.id}
        onChange={(e) => onChange(e.target.value)}
      >
        {providers.map((provider) => (
          <optgroup key={provider} label={PROVIDER_NAMES[provider] ?? provider}>
            {models
              .filter((m) => m.provider === provider)
              .map((m) => (
                <option key={m.id} value={m.id} disabled={!m.available}>
                  {m.available ? m.label : `${m.label} (needs API key)`}
                </option>
              ))}
          </optgroup>
        ))}
      </select>
    </div>
  );
}
