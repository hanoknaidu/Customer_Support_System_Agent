export const TITLE_MAX_LENGTH = 48;
export const FALLBACK_TITLE = "New conversation";

/**
 * Derive a conversation title from the customer's first question.
 *
 * Collapses whitespace, drops leading greetings ("Hi,", "Hello there -"), trims trailing
 * punctuation, capitalises the first letter and cuts at a word boundary. Pure and deterministic, so
 * a Phase 3 LLM-generated title can replace it behind the same call site.
 */
export function generateTitle(firstQuestion: string, maxLength = TITLE_MAX_LENGTH): string {
  let text = firstQuestion.replace(/\s+/g, " ").trim();
  text = text.replace(/^(hi|hello|hey|good (morning|afternoon|evening))( there)?[\s,.!:;-]+/i, "");
  text = text.replace(/[\s.,!?;:]+$/, "");
  if (!text) return FALLBACK_TITLE;

  text = text.charAt(0).toUpperCase() + text.slice(1);
  if (text.length <= maxLength) return text;

  const cut = text.slice(0, maxLength);
  const lastSpace = cut.lastIndexOf(" ");
  // Prefer a word boundary unless it would throw away most of the budget.
  const head = lastSpace > maxLength * 0.6 ? cut.slice(0, lastSpace) : cut;
  return `${head.replace(/[\s.,!?;:-]+$/, "")}…`;
}
