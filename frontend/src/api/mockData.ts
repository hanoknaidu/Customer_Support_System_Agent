/**
 * Phase 1 mock data, taken from the eval fixtures in README.md and the policy KB in _KB/.
 * Everything here is synthetic and is replaced by real API data in Phase 2.
 */
import type { Citation, Customer } from "../types";

export const STORE_NAME = "the store"; // Unbranded for now; one value to change when a brand lands.

export const MOCK_CUSTOMER: Customer = {
  customerId: "CUST1001",
  name: "Jordan Lee",
  email: "jordan.lee@example.com",
};

export interface MockOrder {
  orderNumber: string;
  item: string;
  total: string;
  status: string;
  daysSinceDelivery: number | null;
  refunded: boolean;
  refundAmount?: string;
}

export const MOCK_ORDERS: MockOrder[] = [
  {
    orderNumber: "ORD-100001",
    item: "Linen Summer Dress — Medium",
    total: "$64.80",
    status: "Delivered",
    daysSinceDelivery: 19,
    refunded: false,
  },
  {
    orderNumber: "ORD-100007",
    item: "Trail Running Shoes — US 8",
    total: "$86.40",
    status: "Delivered",
    daysSinceDelivery: 12,
    refunded: true,
    refundAmount: "$80.00",
  },
];

/** KB policy titles, keyed by policy ID (front matter of the matching _KB article). */
export const POLICIES: Record<string, string> = {
  "REF-001": "Refund eligibility: 30 days from delivery",
  "REF-003": "One refund per order",
  "REF-004": "Refund timing by payment method",
  "RET-004": "How to start a return",
  "RET-005": "Return shipping costs: fault-based split",
  "ORD-001": "Cancel an order",
  "ORD-003": "Cancellation after shipment",
  "SHIP-004": "Tracking your order",
  "SHIP-005": "Address changes",
  "SHIP-007": "Delivered but not received (DNR)",
  "DELAY-001": "Delay compensation tiers: $0 / $5 / $15 store credit",
  "DELAY-002": "How lateness is calculated",
  "DMG-001": "Damaged item claims: 30 days, photos required",
  "DMG-002": "Wrong item received",
  "PAY-003": "Duplicate or pending charges",
  "ESC-001": "When we escalate",
  "CON-001": "Contact channels and hours",
};

export function cite(...policyIds: string[]): Citation[] {
  return policyIds.map((policyId) => ({ policyId, title: POLICIES[policyId] ?? null }));
}

export const STARTER_QUESTIONS = [
  "Where is my order?",
  "I want to return my dress",
  "How long do refunds take?",
  "My package arrived damaged",
];
