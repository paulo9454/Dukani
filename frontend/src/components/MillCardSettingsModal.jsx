import { useEffect, useState } from "react";
import API from "../api/client";

export default function MillCardSettingsModal({
  open,
  shop,
  onClose,
  onSaved,
}) {
  const [enabled, setEnabled] = useState(false);
  const [cardValue, setCardValue] = useState("60");
  const [cashPayout, setCashPayout] = useState("50");
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState(false);

  useEffect(() => {
    if (!open || !shop?._id) return;

    let active = true;

    const loadSettings = async () => {
      try {
        setLoading(true);
        setError("");
        setSaved(false);

        const response = await API.get(
          `/api/shop/${shop._id}/mill-card-settings`
        );

        if (!active) return;

        const data = response.data || {};
        setEnabled(data.enabled === true);
        setCardValue(String(data.card_value ?? 60));
        setCashPayout(String(data.cash_payout ?? 50));
      } catch (err) {
        if (active) {
          setError(
            err?.response?.data?.detail ||
              "Failed to load Mill Card settings."
          );
        }
      } finally {
        if (active) setLoading(false);
      }
    };

    loadSettings();

    return () => {
      active = false;
    };
  }, [open, shop?._id]);

  const saveSettings = async (event) => {
    event.preventDefault();

    const value = Number(cardValue);
    const payout = Number(cashPayout);

    if (!Number.isFinite(value) || value <= 0) {
      setError("Card face value must be greater than zero.");
      return;
    }

    if (!Number.isFinite(payout) || payout < 0) {
      setError("Cash payout cannot be negative.");
      return;
    }

    if (payout > value) {
      setError("Cash payout cannot exceed the card face value.");
      return;
    }

    try {
      setSaving(true);
      setError("");
      setSaved(false);

      const response = await API.put(
        `/api/shop/${shop._id}/mill-card-settings`,
        {
          enabled,
          card_value: value,
          cash_payout: payout,
        }
      );

      const data = response.data || {};

      setEnabled(data.enabled === true);
      setCardValue(String(data.card_value ?? value));
      setCashPayout(String(data.cash_payout ?? payout));
      setSaved(true);

      if (onSaved) onSaved();
    } catch (err) {
      setError(
        err?.response?.data?.detail ||
          "Failed to save Mill Card settings."
      );
    } finally {
      setSaving(false);
    }
  };

  if (!open || !shop) return null;

  const inputStyle = {
    width: "100%",
    boxSizing: "border-box",
    padding: "10px 12px",
    border: "1px solid #cbd5e1",
    borderRadius: 7,
    fontSize: 15,
    marginTop: 6,
  };

  const labelStyle = {
    display: "block",
    fontWeight: 600,
    fontSize: 13,
    color: "#334155",
    marginTop: 16,
  };

  return (
    <div
      data-testid="mill-card-settings-modal"
      onClick={(event) => {
        if (event.target === event.currentTarget && !saving) onClose();
      }}
      style={{
        position: "fixed",
        inset: 0,
        zIndex: 10000,
        background: "rgba(15, 23, 42, 0.6)",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        padding: 16,
      }}
    >
      <form
        onSubmit={saveSettings}
        style={{
          background: "#fff",
          color: "#0f172a",
          width: "100%",
          maxWidth: 440,
          maxHeight: "90vh",
          overflowY: "auto",
          borderRadius: 12,
          padding: 22,
          boxShadow: "0 20px 50px rgba(0,0,0,0.2)",
        }}
      >
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            gap: 12,
          }}
        >
          <div>
            <h2 style={{ margin: 0, fontSize: 20 }}>Mill Card settings</h2>
            <p style={{ margin: "5px 0 0", color: "#64748b", fontSize: 13 }}>
              {shop.name || "Selected shop"}
            </p>
          </div>

          <button
            type="button"
            onClick={onClose}
            disabled={saving}
            aria-label="Close"
            style={{
              border: "none",
              background: "transparent",
              fontSize: 24,
              cursor: "pointer",
            }}
          >
            ×
          </button>
        </div>

        {loading ? (
          <p style={{ padding: "24px 0", color: "#64748b" }}>
            Loading settings...
          </p>
        ) : (
          <>
            <label
              style={{
                display: "flex",
                alignItems: "center",
                gap: 10,
                marginTop: 22,
                padding: 13,
                background: "#f1f5f9",
                borderRadius: 8,
                cursor: "pointer",
              }}
            >
              <input
                type="checkbox"
                checked={enabled}
                onChange={(event) => setEnabled(event.target.checked)}
                data-testid="mill-cards-enabled"
              />
              <span style={{ fontWeight: 600 }}>Enable Mill Cards for this shop</span>
            </label>

            <label style={labelStyle}>
              Card face value (KES)
              <input
                type="number"
                min="0.01"
                step="0.01"
                required
                value={cardValue}
                onChange={(event) => setCardValue(event.target.value)}
                style={inputStyle}
                data-testid="mill-card-face-value"
              />
            </label>

            <p style={{ margin: "5px 0 0", color: "#64748b", fontSize: 12 }}>
              This is the full value applied when a Mill Card is accepted or
              used for a purchase.
            </p>

            <label style={labelStyle}>
              Cash payout (KES)
              <input
                type="number"
                min="0"
                step="0.01"
                required
                value={cashPayout}
                onChange={(event) => setCashPayout(event.target.value)}
                style={inputStyle}
                data-testid="mill-card-cash-payout"
              />
            </label>

            <p style={{ margin: "5px 0 0", color: "#64748b", fontSize: 12 }}>
              Used only when exchanging a card for cash. It is separate from
              the card's face value and does not record an actual cash payment.
            </p>
          </>
        )}

        {error && (
          <p
            role="alert"
            style={{
              marginTop: 16,
              padding: 10,
              background: "#fee2e2",
              color: "#991b1b",
              borderRadius: 7,
              fontSize: 13,
            }}
          >
            {error}
          </p>
        )}

        {saved && (
          <p
            role="status"
            style={{
              marginTop: 16,
              color: "#15803d",
              fontWeight: 600,
              fontSize: 13,
            }}
          >
            Mill Card settings saved successfully.
          </p>
        )}

        <div
          style={{
            display: "flex",
            justifyContent: "flex-end",
            gap: 10,
            marginTop: 22,
          }}
        >
          <button
            type="button"
            onClick={onClose}
            disabled={saving}
            style={{
              padding: "10px 14px",
              border: "1px solid #cbd5e1",
              borderRadius: 7,
              background: "#fff",
              cursor: "pointer",
            }}
          >
            Close
          </button>

          <button
            type="submit"
            disabled={loading || saving}
            data-testid="save-mill-card-settings"
            style={{
              padding: "10px 16px",
              border: "none",
              borderRadius: 7,
              background: "#0f766e",
              color: "#fff",
              fontWeight: 600,
              cursor: loading || saving ? "not-allowed" : "pointer",
              opacity: loading || saving ? 0.65 : 1,
            }}
          >
            {saving ? "Saving..." : "Save settings"}
          </button>
        </div>
      </form>
    </div>
  );
}