import { useEffect, useState } from "react";
import API from "../api/client";
import { toast } from "../utils/toast";
import { redirectTop } from "../utils/navigate";

/**
 * PlanBadge — compact "Your plan" chip for the owner header.
 *
 * Reads `/api/owner/shops` (already paginated owner-scoped) and picks the
 * most-urgent subscription across the owner's shops:
 *
 *   1) expired  → red, "Expired · Renew"
 *   2) <= 7 d   → red, "<plan> · Xd left"
 *   3) <= 14 d  → amber, "<plan> · Xd left"
 *   4) active   → green, "<plan> · Xd left"
 *   5) none     → gray, "No active plan · Activate"
 *
 * One-tap: clicking the chip kicks off `/api/owner/shops/{id}/subscribe`
 * (POS Online) for the chosen shop and redirects to Paystack.
 */
const PLAN_LABEL = {
  pos: "POS",
  pos_online: "POS Online",
};

function pickMostUrgent(shops) {
  if (!Array.isArray(shops) || shops.length === 0) return null;
  // Map each shop to a "state" row we can sort.
  const rows = shops.map((s) => {
    const plan = s.subscription_plan || null;
    const status = s.subscription_status || null;
    const rawDays = s.subscription_days_left;
    const parsedDays = rawDays == null ? null : Number(rawDays);
    const daysLeft =
      parsedDays == null || !Number.isFinite(parsedDays)
        ? null
        : Math.max(0, parsedDays);
    const active = status === "active" || status === "trial";
    const expired = status === "expired";
    const isTrial = plan === "trial" || status === "trial";

    return { shop: s, plan, status, active, expired, isTrial, daysLeft };
  });

  // Priority: expired > expiring soon > healthy > inactive.
  rows.sort((a, b) => {
    const score = (r) => {
      if (r.expired) return 100;
      if (!r.active) return -1;
      if (r.daysLeft == null) return 0;
      if (r.daysLeft <= 7) return 80 - r.daysLeft;
      if (r.daysLeft <= 14) return 60 - r.daysLeft;
      return 40 - Math.min(r.daysLeft, 40);
    };
    return score(b) - score(a);
  });
  return rows[0];
}

export default function PlanBadge({ testId = "plan-badge" }) {
  const [row, setRow] = useState(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let cancelled = false;
    API.get("/api/owner/shops")
      .then((r) => {
        if (cancelled) return;
        setRow(pickMostUrgent(r.data || []));
      })
      .catch(() => {
        /* non-fatal — hide badge */
      })
      .finally(() => !cancelled && setLoading(false));
    return () => {
      cancelled = true;
    };
  }, []);

  if (loading || !row) return null;
  // No shops at all → don't clutter header.
  if (!row.shop) return null;

  const { plan, active, expired, isTrial, daysLeft, shop } = row;

  let variant = "muted"; // gray
  let label;
  let cta;

  const planName = isTrial ? "Free trial" : (PLAN_LABEL[plan] || plan);

  if (expired) {
    variant = "danger";
    label = isTrial ? "Trial expired" : "Subscription expired";
    cta = isTrial ? "Upgrade" : "Renew";
  } else if (!active) {
    variant = "muted";
    label = "No active plan";
    cta = "Activate";
  } else if (daysLeft != null && daysLeft <= 7) {
    variant = "danger";
    label = `${planName} · ${daysLeft}d left`;
    cta = isTrial ? "Upgrade" : "Renew";
  } else if (daysLeft != null && daysLeft <= 14) {
    variant = "warn";
    label = `${planName} · ${daysLeft}d left`;
    cta = isTrial ? "Upgrade" : "Renew";
  } else {
    variant = "ok";
    label = daysLeft != null
      ? `${planName} · ${daysLeft}d left`
      : planName;
    cta = null;
  }

  const styles = {
    display: "inline-flex",
    alignItems: "center",
    gap: 6,
    padding: "6px 10px",
    minHeight: 32,
    borderRadius: 999,
    fontSize: 12,
    fontWeight: 700,
    border: "1px solid",
    whiteSpace: "nowrap",
  };
  const palette = {
    ok: { background: "#dcfce7", color: "#15803d", borderColor: "#86efac" },
    warn: { background: "#fef3c7", color: "#92400e", borderColor: "#fcd34d" },
    danger: { background: "#fee2e2", color: "#991b1b", borderColor: "#fca5a5" },
    muted: { background: "#f1f5f9", color: "#334155", borderColor: "#e2e8f0" },
  };

  const renew = async () => {
    if (busy) return;
    try {
      setBusy(true);
      // Default to the existing plan, or pos_online if none.
      const targetPlan = isTrial ? "pos_online" : (plan || "pos_online");
      const res = await API.post(`/api/owner/shops/${shop._id}/subscribe`, {
        plan: targetPlan,
        callback_url: `${window.location.origin}/payment-success`,
      });
      if (res.data?.activated) {
        toast("✅ Plan activated", { variant: "success" });
        setTimeout(() => window.location.reload(), 800);
      } else if (res.data?.authorization_url) {
        toast("Redirecting to Paystack…");
        redirectTop(res.data.authorization_url);
      } else {
        toast("Could not start payment — try again.");
      }
    } catch (err) {
      toast(err?.response?.data?.detail || "Failed to start renewal");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      data-testid={testId}
      style={{ display: "inline-flex", alignItems: "center", gap: 6 }}
    >
      <span style={{ ...styles, ...palette[variant] }} title={shop.name}>
        <span aria-hidden="true">●</span>
        {label}
      </span>
      {cta && (
        <button
          data-testid={`${testId}-renew`}
          onClick={renew}
          disabled={busy}
          style={{
            padding: "6px 12px",
            minHeight: 32,
            background: variant === "danger" ? "#0f172a" : "#16a34a",
            color: "white",
            border: "none",
            borderRadius: 999,
            fontSize: 12,
            fontWeight: 700,
            cursor: busy ? "wait" : "pointer",
            opacity: busy ? 0.7 : 1,
          }}
        >
          {busy ? "…" : cta}
        </button>
      )}
    </div>
  );
}
