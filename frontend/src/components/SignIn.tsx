import { useState, type FormEvent } from "react";
import { signIn, type AuthSession } from "../api/authClient";
import { ApiError, customerMessage } from "../api/http";

interface SignInProps {
  onSignedIn: (session: AuthSession) => void;
  /** Why the customer is here again (session expired), shown above the form. */
  notice?: string | null;
}

const ORDER_PATTERN = /^ORD-\d{4,12}$/i;

function signInMessage(err: unknown): string {
  if (err instanceof ApiError && err.code === "VALIDATION_ERROR") {
    return "Check the order number and email, then try again.";
  }
  return customerMessage(err);
}

/** Customers verify with an order number and the email used at checkout (policy ACCT-001). */
export function SignIn({ onSignedIn, notice }: SignInProps) {
  const [orderNumber, setOrderNumber] = useState("");
  const [email, setEmail] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (submitting) return;
    if (!ORDER_PATTERN.test(orderNumber.trim())) {
      setError("Enter the order number as it appears on your confirmation email, for example ORD-100001.");
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      onSignedIn(await signIn(orderNumber.trim().toUpperCase(), email));
    } catch (err) {
      setError(signInMessage(err));
      setSubmitting(false);
    }
  };

  return (
    <main className="signin">
      <form className="signin__card" onSubmit={submit} noValidate>
        <h1 className="signin__title">Customer support</h1>
        <p className="signin__lede">To find your orders, enter one order number and the email you used at checkout.</p>

        {notice && !error && (
          <p className="signin__notice" role="status">
            {notice}
          </p>
        )}

        <label className="field">
          <span className="field__label">Order number</span>
          <input
            className="field__input"
            name="order_number"
            value={orderNumber}
            onChange={(e) => setOrderNumber(e.target.value)}
            placeholder="ORD-100001"
            autoComplete="off"
            autoCapitalize="characters"
            spellCheck={false}
            required
            aria-invalid={Boolean(error) || undefined}
          />
        </label>

        <label className="field">
          <span className="field__label">Email</span>
          <input
            className="field__input"
            type="email"
            name="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            placeholder="you@example.com"
            autoComplete="email"
            required
            aria-invalid={Boolean(error) || undefined}
          />
        </label>

        {error && (
          <p className="signin__error" role="alert">
            {error}
          </p>
        )}

        <button type="submit" className="signin__submit" disabled={submitting || !orderNumber.trim() || !email.trim()}>
          {submitting ? "Checking…" : "Continue"}
        </button>
      </form>
    </main>
  );
}
