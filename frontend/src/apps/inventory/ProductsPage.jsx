import { useCallback, useEffect, useState } from "react";
import { getProducts } from "../../api/products";

import ProductModal from "../../components/ProductModal";
import RestockModal from "../../components/RestockModal";
import DamageModal from "../../components/DamageModal";
import ProductImage from "../../components/ProductImage";
import API from "../../api/client";
import DEFAULT_CATEGORIES, { categoryLabel } from "../../constants/categories";
import { formatBaseStock } from "../../utils/productTypes";

function ProductsPage({ shopId }) {
  const [products, setProducts] = useState([]);
  const [loading, setLoading] = useState(false);
  const [categoryFilter, setCategoryFilter] = useState("");

  const [showModal, setShowModal] = useState(false);
  const [editProduct, setEditProduct] = useState(null);

  const [restockProductItem, setRestockProductItem] = useState(null);
  const [damageProductItem, setDamageProductItem] = useState(null);
  const [damageHistory, setDamageHistory] = useState([]);
  const [categories, setCategories] = useState([]);

  // =========================
  // LOAD PRODUCTS
  // =========================
  const load = useCallback(async () => {
    setLoading(true);
    try {
      const data = await getProducts({ shop_id: shopId });
      setProducts(data || []);
    } catch (err) {
      console.error("Failed to load products", err);
    } finally {
      setLoading(false);
    }
  }, [shopId]);

  const loadDamageHistory = useCallback(async () => {
    try {
      const res = await API.get("/api/damaged-stock");
      const records = Array.isArray(res.data) ? res.data : [];
      setDamageHistory(
        records.filter((item) => String(item.shop_id) === String(shopId))
      );
    } catch (err) {
      console.error("Failed to load damaged stock history", err);
      setDamageHistory([]);
    }
  }, [shopId]);

  useEffect(() => {
    if (shopId) {
      load();
      loadDamageHistory();
    }
  }, [shopId, load, loadDamageHistory]);
  
  useEffect(() => {
  if (!shopId) return;

  const loadCategories = async () => {
    try {
      const res = await API.get(`/api/categories?shop_id=${shopId}`);
      setCategories(res.data || []);
    } catch (err) {
      console.error("Failed to load categories", err);
      setCategories([]);
    }
  };

  loadCategories();
}, [shopId]);

  // =========================
  // PROFIT CALC
  // =========================
  
  const getCategoryName = (category_id) => {
  const cat = categories.find((c) => c._id === category_id);
  return cat ? `${cat.icon} ${cat.name}` : "Uncategorized";
};
  const getProfit = (p) => {
    const buy = Number(p.buying_price || 0);
    const sell = Number(p.price || 0);
    return (sell - buy).toFixed(2);
  };

  // Human-readable stock summary that respects the new product types.
  const renderStock = (p) => {
    if (
      p.product_type === "unit_based" &&
      Array.isArray(p.selling_units) &&
      p.selling_units.length > 0
    ) {
      return formatBaseStock(p.base_stock_quantity, p.base_unit);
    }
    if (
      p.product_type === "variant" &&
      Array.isArray(p.variants) &&
      p.variants.length > 0
    ) {
      const total = p.variants.reduce(
        (sum, v) => sum + Number(v.stock || 0),
        0,
      );
      return `${total} (${p.variants.length} variants)`;
    }
    return `${p.stock ?? 0}`;
  };

  // Compute low-stock state matching the backend analyzer so the inventory
  // list can highlight items that need attention.
  const computeLowStock = (p) => {
    const threshold = Number(p.low_stock_threshold ?? 5);
    if (
      p.product_type === "unit_based" &&
      Array.isArray(p.selling_units) &&
      p.selling_units.length > 0
    ) {
      const base = Number(p.base_stock_quantity || 0);
      const sizes = p.selling_units
        .map((u) => Number(u.quantity || 0))
        .filter((n) => n > 0);
      if (!sizes.length) return null;
      const smallest = Math.min(...sizes);
      const packs = smallest > 0 ? Math.floor(base / smallest) : 0;
      if (packs <= 0)
        return { tone: "red", label: "Sold out" };
      if (packs <= threshold)
        return { tone: "amber", label: `Only ${packs} packs left` };
      return null;
    }
    if (
      p.product_type === "variant" &&
      Array.isArray(p.variants) &&
      p.variants.length > 0
    ) {
      const lows = p.variants.filter(
        (v) => Number(v.stock || 0) <= threshold,
      );
      if (!lows.length) return null;
      const allOut = lows.every((v) => Number(v.stock || 0) <= 0);
      const label = lows
        .map((v) => `${v.name} (${Number(v.stock || 0)})`)
        .join(", ");
      return { tone: allOut ? "red" : "amber", label };
    }
    const s = Number(p.stock || 0);
    if (s <= 0) return { tone: "red", label: "Sold out" };
    if (s <= threshold) return { tone: "amber", label: `Only ${s} left` };
    return null;
  };

  const renderTypeBadge = (p) => {
    if (
      p.product_type === "unit_based" &&
      Array.isArray(p.selling_units) &&
      p.selling_units.length > 0
    ) {
      return (
        <span
          data-testid={`inventory-type-${p._id}`}
          style={{
            background: "#0ea5e9",
            color: "#fff",
            fontSize: 10,
            padding: "2px 6px",
            borderRadius: 6,
            fontWeight: 700,
            textTransform: "uppercase",
            letterSpacing: 0.3,
            marginLeft: 6,
          }}
        >
          Units
        </span>
      );
    }
    if (
      p.product_type === "variant" &&
      Array.isArray(p.variants) &&
      p.variants.length > 0
    ) {
      return (
        <span
          data-testid={`inventory-type-${p._id}`}
          style={{
            background: "#a855f7",
            color: "#fff",
            fontSize: 10,
            padding: "2px 6px",
            borderRadius: 6,
            fontWeight: 700,
            textTransform: "uppercase",
            letterSpacing: 0.3,
            marginLeft: 6,
          }}
        >
          Variants
        </span>
      );
    }
    return null;
  };

  return (
    <div style={{ padding: 20 }}>

      {/* =========================
          HEADER
      ========================= */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
        <h2>📦 Products</h2>

        <button
          onClick={() => {
            setEditProduct(null);
            setShowModal(true);
          }}
          style={{
            background: "#2563eb",
            color: "#fff",
            padding: "10px 15px",
            border: "none",
            borderRadius: 6,
            cursor: "pointer",
          }}
        >
          ➕ Add Product
        </button>
      </div>

      {/* =========================
          FILTER BY CATEGORY
      ========================= */}
      <div style={{ margin: "12px 0" }}>
        <label style={{ fontSize: 13, marginRight: 8 }}>Filter by category:</label>
        <select
          value={categoryFilter}
          onChange={(e) => setCategoryFilter(e.target.value)}
          data-testid="products-category-filter"
          style={{ padding: 6 }}
        >
          <option value="">All categories</option>
          {DEFAULT_CATEGORIES.map((c) => (
            <option key={c.value} value={c.value}>{c.label}</option>
          ))}
        </select>
      </div>

      {/* =========================
          LIST
      ========================= */}
      {loading && <p>Loading...</p>}

      {!loading && products.length === 0 && (
        <p>No products yet</p>
      )}

      {products
        .filter((p) => !categoryFilter || p.category === categoryFilter)
        .map((p) => (
        <div
          key={p._id}
          className="dk-card"
          data-testid={`inventory-product-${p._id}`}
          style={{
            border: "1px solid #e2e8f0",
            padding: 12,
            marginTop: 10,
            borderRadius: 10,
            background: "#fff",
            display: "flex",
            gap: 12,
            alignItems: "flex-start",
            boxShadow: "0 1px 2px rgba(15,23,42,0.05)",
          }}
        >
          <div style={{ flexShrink: 0, width: 84 }}>
            <ProductImage product={p} alt={p.name} height={84} />
          </div>

          <div style={{ flex: 1, minWidth: 0 }}>
            <b style={{ color: "#0f172a" }}>{p.name}</b>
            {renderTypeBadge(p)}
            {(() => {
              const ls = computeLowStock(p);
              if (!ls) return null;
              const palette =
                ls.tone === "red"
                  ? { bg: "#fee2e2", fg: "#991b1b", icon: "🔴" }
                  : { bg: "#fef3c7", fg: "#92400e", icon: "🟠" };
              return (
                <span
                  data-testid={`inventory-lowstock-${p._id}`}
                  style={{
                    background: palette.bg,
                    color: palette.fg,
                    fontSize: 11,
                    padding: "2px 6px",
                    borderRadius: 6,
                    fontWeight: 700,
                    marginLeft: 6,
                  }}
                  title={ls.label}
                >
                  {palette.icon} {ls.label}
                </span>
              );
            })()}

            <div
              style={{ fontSize: 13, color: "#334155", marginTop: 2 }}
              data-testid={`inventory-stock-${p._id}`}
            >
              📂 {categoryLabel(p.category) || getCategoryName(p.category_id) || "Uncategorized"} | 📦 {renderStock(p)} | 🧾 {p.unit_type}
            </div>

            <div style={{ marginTop: 4, color: "#0f172a" }}>
              💰 Buy: {p.buying_price} | Sell: {p.price}
              {p.wholesale_price ? ` | Wholesale: ${p.wholesale_price}` : ""}
            </div>

            <div style={{ color: "#15803d", fontWeight: 700 }}>
              Profit: KES {getProfit(p)}
            </div>

            {/* =========================
                ACTIONS
            ========================= */}
            <div style={{ marginTop: 10, display: "flex", gap: 8, flexWrap: "wrap" }}>
              <button
                data-testid={`inventory-edit-${p._id}`}
                onClick={() => {
                  setEditProduct(p);
                  setShowModal(true);
                }}
              >
                ✏ Edit
              </button>

              <button
                data-testid={`inventory-restock-${p._id}`}
                onClick={() => setRestockProductItem(p)}
              >
                📦 Restock
              </button>
              <button
                data-testid={`inventory-damage-${p._id}`}
                onClick={() => setDamageProductItem(p)}
              >
                ⚠️ Record Damage
              </button>
            </div>
          </div>
        </div>
      ))}

      {/* =========================
          PRODUCT MODAL
      ========================= */}
      <section
        data-testid="inventory-damage-history"
        style={{ marginTop: 28 }}
      >
        <h3>⚠️ Damaged Stock History</h3>

        {damageHistory.length === 0 ? (
          <p style={{ color: "#64748b" }}>No damaged stock recorded for this shop.</p>
        ) : (
          <div style={{ display: "grid", gap: 8 }}>
            {[...damageHistory]
              .sort((a, b) => new Date(b.created_at) - new Date(a.created_at))
              .map((item) => (
                <div
                  key={item._id}
                  style={{
                    border: "1px solid #e2e8f0",
                    borderRadius: 8,
                    padding: 12,
                    background: "#fff",
                  }}
                >
                  <strong>{item.product_name || "Product"}</strong>
                  <div style={{ fontSize: 13, marginTop: 4 }}>
                    Quantity: {item.qty} {item.unit_label || item.variant_name || ""}
                  </div>
                  {item.base_quantity != null && (
                    <div style={{ fontSize: 13 }}>
                      Stock deducted: {item.base_quantity} {item.base_unit}
                    </div>
                  )}
                  <div style={{ fontSize: 13 }}>
                    Reason: {item.reason || "Unspecified"}
                  </div>
                  <div style={{ fontSize: 13, color: "#b91c1c", fontWeight: 700 }}>
                    Recorded loss: KES {Number(item.loss_value || 0).toFixed(2)}
                  </div>
                  <div style={{ fontSize: 12, color: "#64748b", marginTop: 4 }}>
                    {item.created_at
                      ? new Date(item.created_at).toLocaleString()
                      : "Date unavailable"}
                  </div>
                </div>
              ))}
          </div>
        )}
      </section>
      {showModal && (
        <ProductModal
          open={showModal}
          product={editProduct}
          shopId={shopId}
          onClose={() => {
            setShowModal(false);
            setEditProduct(null);
          }}
          onSuccess={load}
        />
      )}

      {/* =========================
          RESTOCK MODAL
      ========================= */}
      {restockProductItem && (
        <RestockModal
          open={true}
          product={restockProductItem}
          onClose={() => setRestockProductItem(null)}
          onSuccess={load}
        />
      )}
      {damageProductItem && (
        <DamageModal
          open={true}
          product={damageProductItem}
          onClose={() => setDamageProductItem(null)}
          onSuccess={async () => {
            await Promise.all([load(), loadDamageHistory()]);
          }}
        />
      )}
    </div>
  );
}

export default ProductsPage;





