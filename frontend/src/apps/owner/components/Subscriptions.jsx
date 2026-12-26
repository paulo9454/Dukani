import { useCallback, useEffect, useState } from "react";
import API from "../../../api/client";
import { toast } from "../../../utils/toast";
import { redirectTop } from "../../../utils/navigate";

const PLANS = [
  {
    id: "pos",
    name: "POS",
    price: 500,
    description: "Point of Sale and shop operations.",
    features: ["Point of Sale", "Inventory management", "Sales and reports"],
  },
  {
    id: "pos_online",
    name: "POS + Online",
    price: 1000,
    description: "Everything in POS, plus your online storefront.",
    features: ["Everything in POS", "Online storefront", "Online customer orders"],
    recommended: true,
  },
];

function statusLabel(shop) {
  const status = String(shop.subscription_status || "").toLowerCase();
  if (status === "trial" || shop.subscription_plan === "trial") return "Free trial";
  if (status === "active") return "Active";
  if (status === "expired") return "Expired";
  return "Inactive";
}

function statusColor(shop) {
  const label = statusLabel(shop);
  if (label === "Active" || label === "Free trial") {
    return { color: "#166534", background: "#dcfce7" };
  }
  if (label === "Expired") return { color: "#991b1b", background: "#fee2e2" };
  return { color: "#475569", background: "#f1f5f9" };
}

export default function Subscriptions() {
  const [shops, setShops] = useState([]);
  const [loading, setLoading] = useState(true);
  const [busyKey, setBusyKey] = useState("");

  const loadShops = useCallback(async () => {
    setLoading(true);
    try {
      const response = await API.get("/api/owner/shops");
      const data = Array.isArray(response.data) ? response.data : response.data?.data || [];
      setShops(data);
    } catch (error) {
      console.error("Subscription shops load failed:", error);
      toast(error?.response?.data?.detail || "Could not load your shops.");
      setShops([]);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadShops();
  }, [loadShops]);

  const startCheckout = async (shop, plan) => {
    const key = `${shop._id}:${plan.id}`;
    if (busyKey) return;

    setBusyKey(key);
    try {
      const response = await API.post(`/api/owner/shops/${shop._id}/subscribe`, {
        plan: plan.id,
        callback_url: `${window.location.origin}/payment-success`,
      });

      if (response.data?.activated) {
        toast("Subscription activated.", { variant: "success" });
        await loadShops();
        return;
      }

      if (response.data?.authorization_url) {
        toast("Opening secure Paystack checkout…");
        redirectTop(response.data.authorization_url);
        return;
      }

      toast("Paystack did not return a checkout link. Please try again.");
    } catch (error) {
      toast(error?.response?.data?.detail || "Could not start subscription checkout.");
    } finally {
      setBusyKey("");
    }
  };

  return (
    <main style={{ maxWidth: 1180, margin: "0 auto" }} data-testid="owner-subscriptions-page">
      <div style={{ marginBottom: 20 }}>
        <h2 style={{ margin: "0 0 6px", color: "#0f172a" }}>💳 Subscriptions &amp; Billing</h2>
        <p style={{ margin: 0, color: "#64748b" }}>
          Manage each shop's plan separately. Payments are confirmed by Paystack before a plan is activated.
        </p>
      </div>

      {loading ? (
        <p style={{ color: "#64748b" }}>Loading your shops…</p>
      ) : shops.length === 0 ? (
        <section style={panelStyle}>
          <h3 style={{ marginTop: 0 }}>No shops yet</h3>
          <p style={{ color: "#64748b" }}>Create a shop first, then return here to choose its subscription.</p>
          <button type="button" onClick={() => window.location.assign("/owner")} style={secondaryButton}>
            Go to Owner Dashboard
          </button>
        </section>
      ) : (
        <div style={{ display: "grid", gap: 18 }}>
          {shops.map((shop) => {
            const label = statusLabel(shop);
            const badge = statusColor(shop);
            const days = Number(shop.subscription_days_left);
            const hasDays = shop.subscription_days_left !== null &&
              shop.subscription_days_left !== undefined &&
              Number.isFinite(days);
            const trialActive = label === "Free trial" && hasDays && days > 0;

            return (
              <section key={shop._id} data-testid={`subscription-shop-${shop._id}`} style={panelStyle}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 12, flexWrap: "wrap" }}>
                  <div>
                    <h3 style={{ margin: "0 0 6px", color: "#0f172a" }}>🏪 {shop.name || "Shop"}</h3>
                    <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                      <span style={{ fontSize: 12, fontWeight: 700, padding: "4px 9px", borderRadius: 999, ...badge }}>
                        {label}
                      </span>
                      <span style={{ color: "#64748b", fontSize: 13 }}>
                        Current plan: <b>{shop.subscription_plan || "Not set"}</b>
                      </span>
                      {hasDays && (
                        <span style={{ color: "#64748b", fontSize: 13 }}>
                          {label === "Free trial" ? `${days} trial day(s) remaining` : `${days} day(s) remaining`}
                        </span>
                      )}
                    </div>
                  </div>
                  <span style={{ color: "#94a3b8", fontSize: 11, overflowWrap: "anywhere" }}>Shop ID: {shop._id}</span>
                </div>

                {trialActive && (
                  <p
                    role="status"
                    style={{
                      margin: "14px 0 0",
                      padding: "10px 12px",
                      borderRadius: 8,
                      color: "#854d0e",
                      background: "#fef9c3",
                      fontSize: 13,
                    }}
                  >
                    Your free trial is still active. Paid checkout becomes available after the trial expires.
                  </p>
                )}

                <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(230px, 1fr))", gap: 12, marginTop: 18 }}>
                  {PLANS.map((plan) => {
                    const busy = busyKey === `${shop._id}:${plan.id}`;
                    const isCurrent = shop.subscription_plan === plan.id && label === "Active";
                    return (
                      <article
                        key={plan.id}
                        style={{
                          border: plan.recommended ? "2px solid #16a34a" : "1px solid #e2e8f0",
                          borderRadius: 12,
                          padding: 16,
                          background: "#fff",
                          minWidth: 0,
                        }}
                      >
                        <div style={{ display: "flex", justifyContent: "space-between", gap: 8, alignItems: "center" }}>
                          <h4 style={{ margin: 0, color: "#0f172a" }}>{plan.name}</h4>
                          {plan.recommended && (
                            <span style={{ fontSize: 10, fontWeight: 800, color: "#166534", background: "#dcfce7", padding: "4px 7px", borderRadius: 999 }}>
                              FULL PACKAGE
                            </span>
                          )}
                        </div>
                        <div style={{ margin: "12px 0 4px", color: "#0f172a" }}>
                          <strong style={{ fontSize: 27 }}>KES {plan.price.toLocaleString("en-KE")}</strong>
                          <span style={{ color: "#64748b", fontSize: 12 }}> / 30 days</span>
                        </div>
                        <p style={{ color: "#64748b", fontSize: 13, minHeight: 36, margin: "6px 0 10px" }}>{plan.description}</p>
                        <ul style={{ color: "#334155", fontSize: 13, paddingLeft: 19, margin: "0 0 16px", lineHeight: 1.8 }}>
                          {plan.features.map((feature) => <li key={feature}>{feature}</li>)}
                        </ul>
                        <button
                          type="button"
                          data-testid={`subscribe-${shop._id}-${plan.id}`}
                          disabled={Boolean(busyKey) || trialActive}
                          onClick={() => startCheckout(shop, plan)}
                          style={{
                            ...primaryButton,
                            background: plan.recommended ? "#15803d" : "#2563eb",
                            opacity: busyKey && !busy ? 0.6 : 1,
                            cursor: busyKey ? "wait" : "pointer",
                          }}
                        >
                          {busy
                            ? "Connecting to Paystack…"
                            : trialActive
                              ? "Available after trial"
                              : isCurrent
                                ? "Renew this plan"
                                : `Choose ${plan.name}`}
                        </button>
                      </article>
                    );
                  })}
                </div>
              </section>
            );
          })}
        </div>
      )}

      <p style={{ color: "#64748b", fontSize: 12, marginTop: 18 }}>
        Your shop is not upgraded by clicking a plan. Complete payment on Paystack; Dukani activates the subscription only after the verified payment confirmation.
      </p>
    </main>
  );
}

const panelStyle = {
  background: "#fff",
  border: "1px solid #e2e8f0",
  borderRadius: 12,
  padding: 18,
  boxShadow: "0 2px 8px rgba(15, 23, 42, 0.03)",
};

const primaryButton = {
  width: "100%",
  minHeight: 44,
  border: 0,
  borderRadius: 8,
  color: "#fff",
  padding: "10px 14px",
  fontWeight: 700,
};

const secondaryButton = {
  minHeight: 40,
  border: "1px solid #cbd5e1",
  borderRadius: 8,
  background: "#fff",
  color: "#0f172a",
  padding: "8px 14px",
  fontWeight: 600,
  cursor: "pointer",
};
