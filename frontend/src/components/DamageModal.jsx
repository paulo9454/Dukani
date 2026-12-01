import { useEffect, useState } from "react";
import API from "../api/client";

const EMPTY_ARRAY = [];

function DamageModal({ open, product, onClose, onSuccess }) {
  const [qty, setQty] = useState("1");
  const [reason, setReason] = useState("");
  const [variantName, setVariantName] = useState("");
  const [unitLabel, setUnitLabel] = useState("");
  const [loading, setLoading] = useState(false);

  const type = product?.product_type || "standard";
  const variants = product?.variants || EMPTY_ARRAY;
  const sellingUnits = product?.selling_units || EMPTY_ARRAY;

  useEffect(() => {
    setQty("1");
    setReason("");
    setVariantName(variants[0]?.name || "");
    setUnitLabel(sellingUnits[0]?.label || "");
  }, [product?._id, open, variants, sellingUnits]);

  if (!open || !product) return null;

  const amount = Number(qty);
  const selectedVariant = variants.find((v) => v.name === variantName);
  const selectedUnit = sellingUnits.find((u) => u.label === unitLabel);

  const available = type === "variant"
    ? Number(selectedVariant?.stock || 0)
    : type === "unit_based"
      ? Number(product.base_stock_quantity || 0)
      : Number(product.stock || 0);

  const unitQuantity = Number(selectedUnit?.quantity || 0);
  const maxQuantity = type === "unit_based" && unitQuantity > 0
    ? Math.floor(available / unitQuantity)
    : available;

  const valid = Number.isFinite(amount) &&
    amount > 0 &&
    amount <= maxQuantity &&
    (type !== "standard" || Number.isInteger(amount)) &&
    (type !== "variant" || Boolean(selectedVariant)) &&
    (type !== "unit_based" || Boolean(selectedUnit));

  const submit = async () => {
    if (!valid) {
      alert("Enter a valid damage quantity within the available stock.");
      return;
    }

    const payload = {
      product_id: product._id,
      qty: amount,
      reason: reason.trim() || "unspecified",
      ...(type === "variant" ? { variant_name: variantName } : {}),
      ...(type === "unit_based" ? { unit_label: unitLabel } : {}),
    };

    try {
      setLoading(true);
      await API.post("/api/damaged-stock", payload);
      await onSuccess?.();
      onClose();
    } catch (err) {
      alert(err?.response?.data?.detail || "Failed to record damaged stock");
    } finally {
      setLoading(false);
    }
  };

  return (
    <div style={styles.backdrop}>
      <div style={styles.modal}>
        <h3>Record damaged stock</h3>
        <p style={styles.muted}>{product.name}</p>

        {type === "variant" && (
          <label style={styles.field}>
            Variant
            <select value={variantName} onChange={(e) => setVariantName(e.target.value)}>
              {variants.map((v) => (
                <option key={v.name} value={v.name}>
                  {v.name} — {v.stock ?? 0} available
                </option>
              ))}
            </select>
          </label>
        )}

        {type === "unit_based" && (
          <label style={styles.field}>
            Selling unit
            <select value={unitLabel} onChange={(e) => setUnitLabel(e.target.value)}>
              {sellingUnits.map((u) => (
                <option key={u.label} value={u.label}>
                  {u.label} — {u.quantity} {product.base_unit}
                </option>
              ))}
            </select>
          </label>
        )}

        <label style={styles.field}>
          {type === "unit_based" ? "Number of selling units damaged" : "Quantity damaged"}
          <input
            type="number"
            min="0"
            step={type === "standard" ? "1" : "any"}
            value={qty}
            onChange={(e) => setQty(e.target.value)}
            placeholder="Enter quantity"
          />
        </label>

        <p style={styles.muted}>
          Available: {type === "unit_based"
            ? `${maxQuantity} ${unitLabel || "units"}`
            : `${available} ${type === "variant" ? "items" : "items"}`}
        </p>

        <label style={styles.field}>
          Reason (optional)
          <input
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            maxLength={250}
            placeholder="e.g. Broken, expired, spoiled"
          />
        </label>

        <div style={styles.actions}>
          <button onClick={onClose} disabled={loading}>Cancel</button>
          <button onClick={submit} disabled={loading || !valid}>
            {loading ? "Saving..." : "Record damage"}
          </button>
        </div>
      </div>
    </div>
  );
}

const styles = {
  backdrop: {
    position: "fixed",
    inset: 0,
    background: "rgba(0,0,0,0.5)",
    display: "flex",
    justifyContent: "center",
    alignItems: "center",
    zIndex: 1000,
  },
  modal: {
    width: 440,
    maxWidth: "calc(100vw - 32px)",
    background: "#fff",
    padding: 20,
    borderRadius: 10,
    color: "#222",
    maxHeight: "90vh",
    overflowY: "auto",
  },
  muted: { color: "#64748b", fontSize: 13 },
  field: { display: "grid", gap: 6, marginTop: 14, fontSize: 14 },
  actions: {
    display: "flex",
    justifyContent: "space-between",
    gap: 10,
    marginTop: 20,
  },
};

export default DamageModal;
