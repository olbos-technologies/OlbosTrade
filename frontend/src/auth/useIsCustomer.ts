import type { Features } from "../utils/customerMode";
import { useAuthOptional } from "./AuthContext";

/**
 * True only when the server said this signed-in user is NOT the operator.
 *
 * Sign-in switched off, an older server, or a lookup that failed all read as "not a customer", which keeps the emergency stop and the desk
 * state on screen. Hiding those from the operator by mistake is worse than showing a customer controls the server refuses anyway.
 */
export function useIsCustomer(): boolean {
  return useCustomerFeatures() !== null;
}

const NONE: Features = {};

/** What this customer's plan includes, or null for anybody who is not known to be a customer. */
export function useCustomerFeatures(): Features | null {
  const auth = useAuthOptional();
  return auth?.phase === "signed-in" && auth.user?.operator === false ? auth.user.features ?? NONE : null;
}
