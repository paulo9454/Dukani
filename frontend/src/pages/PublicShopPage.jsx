import { useEffect, useMemo, useState } from "react";
import API from "../api/client";
import CheckoutModal from "../components/CheckoutModal";
import DEFAULT_CATEGORIES, { categoryLabel } from "../constants/categories";
import ProductImage from "../components/ProductImage";

/**
 * Public Shop Page — Shopify-style /shop/:slug
 * Anyone (no auth required) can browse a shop's products.
 */
export default function PublicShopPage({ slug }) {
  const [shop, setShop] = useState(null);
  const [products, setProducts] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [cart, setCart] = useState([]);
  const [pickerProduct, setPickerProduct] = useState(null);
  const [checkoutOpen, setCheckoutOpen] = useState(false);
  const [activeCategory, setActiveCategory] = useState("all");
  const [searchQuery, setSearchQuery] = useState("");
  const [searchOpen, setSearchOpen] = useState(false);
  const [activePanel, setActivePanel] = useState(null);

  // Track-order popup state
  const [trackPhone, setTrackPhone] = useState("");
  const [trackLoading, setTrackLoading] = useState(false);
  const [trackError, setTrackError] = useState("");

  const visibleProducts = useMemo(() => {
    const query = searchQuery.trim().toLowerCase();

    return products.filter((p) => {
      const matchesCategory =
        activeCategory === "all" || (p.category || "") === activeCategory;

      const searchableText = [
        p.name,
        p.category,
        p.description,
        p.brand,
      ].filter(Boolean).join(" ").toLowerCase();

      return matchesCategory && (!query || searchableText.includes(query));
    });
  }, [products, activeCategory, searchQuery]);

  useEffect(() => {
    const load = async () => {
      try {
        setLoading(true);
        const [s, p] = await Promise.all([
          API.get(`/api/public/shop/${slug}`),
          API.get(`/api/public/shop/${slug}/products`),
        ]);
        setShop(s.data);
        // Backward-compat: backend now returns {items, page, total, has_more}
        const list = Array.isArray(p.data) ? p.data : (p.data?.items || []);
        setProducts(list);

        // 🌍 SEO: dynamic title + description
        if (s.data?.name) {
          document.title = `${s.data.name} · Dukayko`;
          let desc = document.querySelector("meta[name=description]");
          if (!desc) {
            desc = document.createElement("meta");
            desc.setAttribute("name", "description");
            document.head.appendChild(desc);
          }
          desc.setAttribute(
            "content",
            s.data.description ||
              `Buy from ${s.data.name} online — fast checkout via M-Pesa or Card.`
          );
        }

        // 📊 Analytics — view_shop
        try {
          await API.post("/api/analytics/track", {
            event_type: "view_shop",
            shop_id: s.data?._id,
          });
        } catch (analyticsError) {
          console.debug("Shop view analytics unavailable:", analyticsError);
        }
      } catch (err) {
        setError(err?.response?.data?.detail || "Could not load shop");
      } finally {
        setLoading(false);
      }
    };
    load();
  }, [slug]);

  const formatKES = (n) => "KES " + Number(n || 0).toLocaleString();

  const addToCart = (p, choice = {}) => {
    const key = choice.unit_label || choice.variant_name || "default";
    const lineId = `${p._id}::${key}`;
    setCart((prev) => {
      const found = prev.find((x) => x._lineId === lineId);
      if (found) {
        return prev.map((x) =>
          x._lineId === lineId ? { ...x, qty: x.qty + 1 } : x,
        );
      }
      // Resolve the effective price for this choice
      let effectivePrice = Number(p.price || 0);
      let label = "";
      if (p.product_type === "unit_based" && choice.unit_label) {
        const u = (p.selling_units || []).find((x) => x.label === choice.unit_label);
        effectivePrice = Number(u?.price || 0);
        label = ` · ${choice.unit_label}`;
      } else if (p.product_type === "variant" && choice.variant_name) {
        const v = (p.variants || []).find((x) => x.name === choice.variant_name);
        effectivePrice = Number(v?.price || p.price || 0);
        label = ` · ${choice.variant_name}`;
      }
      return [
        ...prev,
        {
          ...p,
          _lineId: lineId,
          qty: 1,
          name: p.name + label,
          price: effectivePrice,
          unit_label: choice.unit_label || null,
          variant_name: choice.variant_name || null,
        },
      ];
    });
    // 📊 Analytics
    API.post("/api/analytics/track", {
      event_type: "add_to_cart",
      shop_id: shop?._id,
      metadata: { product_id: p._id, name: p.name, choice },
    }).catch(() => {});
  };

  const removeFromCart = (lineId) =>
    setCart((prev) => prev.filter((x) => x._lineId !== lineId));

  const changeQty = (lineId, delta) =>
    setCart((prev) =>
      prev
        .map((x) =>
          x._lineId === lineId ? { ...x, qty: Math.max(0, x.qty + delta) } : x,
        )
        .filter((x) => x.qty > 0),
    );

  const cartTotal = cart.reduce(
    (sum, x) => sum + Number(x.price || 0) * x.qty,
    0
  );

  const lookupOrder = async () => {
    const clean = (trackPhone || "").replace(/\s|-/g, "");
    if (!clean || clean.length < 7) {
      setTrackError("Please enter a valid phone number");
      return;
    }
    try {
      setTrackError("");
      setTrackLoading(true);
      const res = await API.get(
        `/api/orders/lookup?phone=${encodeURIComponent(clean)}&slug=${encodeURIComponent(slug)}`
      );
      const id = res.data?.order_id;
      if (id) {
        window.location.href = `/track/${id}?contact=${encodeURIComponent(clean)}`;
      } else {
        setTrackError("No orders found for that phone number.");
      }
    } catch (err) {
      setTrackError(
        err?.response?.status === 404
          ? "No orders found for that phone number."
          : err?.response?.data?.detail || "Could not look up order"
      );
    } finally {
      setTrackLoading(false);
    }
  };

  if (loading)
    return (
      <div style={shellStyle}>
        <div style={{ padding: 40 }}>Loading shop…</div>
      </div>
    );

  if (error)
    return (
      <div style={shellStyle}>
        <div style={{ padding: 40 }}>
          <h2>😕 Shop unavailable</h2>
          <p style={{ color: "#666" }}>{error}</p>
          <button onClick={() => (window.location.href = "/")}>← Home</button>
        </div>
      </div>
    );

  return (
    <div
      style={shellStyle}
    >
      {/* CUSTOMER STOREFRONT NAVIGATION */}
      <header style={storeNavStyle}>
        <a href={`/shop/${slug}`} style={storeBrandStyle}>
          {shop?.logo ? (
            <img src={shop.logo} alt="" style={storeNavLogoStyle} />
          ) : (
            <span style={storeNavLogoFallbackStyle}>
              {(shop?.name || "S").charAt(0).toUpperCase()}
            </span>
          )}
          <span style={storeNameStyle}>{shop?.name || "Online shop"}</span>
        </a>

        <nav style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "flex-end",
          gap: 8,
          flexShrink: 0,
        }} aria-label="Shop navigation">

          <button
            type="button"
            onClick={() => {
              if (searchOpen) setSearchQuery("");
              setSearchOpen(!searchOpen);
            }}
            aria-label={searchOpen ? "Close product search" : "Search products"}
            aria-expanded={searchOpen}
            title="Search products"
            style={{
              width: 44,
              height: 44,
              display: "grid",
              placeItems: "center",
              border: 0,
              borderRadius: 8,
              background: "transparent",
              color: "#334155",
              cursor: "pointer",
            }}
          >
            <svg width="23" height="23" viewBox="0 0 24 24"
              fill="none" stroke="currentColor" strokeWidth="1.8"
              strokeLinecap="round" strokeLinejoin="round"
              aria-hidden="true">
              <circle cx="10.8" cy="10.8" r="7" />
              <path d="m16 16 5 5" />
            </svg>
          </button>

          <button
            type="button"
            onClick={() => setActivePanel(activePanel === "menu" ? null : "menu")}
            aria-label="Open shop menu"
            aria-expanded={activePanel === "menu"}
            title="Shop menu"
            data-testid="public-shop-menu"
            style={{
              width: 44,
              height: 44,
              display: "grid",
              placeItems: "center",
              border: 0,
              borderRadius: 8,
              background: "transparent",
              color: "#334155",
              cursor: "pointer",
            }}
          >
            <svg
              width="24"
              height="24"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              aria-hidden="true"
            >
              <path d="M4 6h16M4 12h16M4 18h16" />
            </svg>
          </button>

          <button
            type="button"
            onClick={() => setActivePanel(activePanel === "cart" ? null : "cart")}
            aria-label={`Shopping cart, ${cart.reduce((sum, item) => sum + item.qty, 0)} items`}
            aria-expanded={activePanel === "cart"}
            title="Shopping cart"
            data-testid="public-shop-cart"
            style={{
              minWidth: 44,
              height: 44,
              padding: "0 8px",
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
              gap: 6,
              border: 0,
              borderRadius: 8,
              background: "transparent",
              color: "#334155",
              cursor: "pointer",
            }}
          >
            <svg width="24" height="24" viewBox="0 0 24 24"
              fill="none" stroke="currentColor" strokeWidth="1.7"
              strokeLinecap="round" strokeLinejoin="round"
              aria-hidden="true">
              <path d="M5 8h14l1 13H4L5 8Z" />
              <path d="M9 9V6a3 3 0 0 1 6 0v3" />
            </svg>
            <span style={{
              fontSize: 12,
              fontWeight: 750,
              color: "#15803d",
            }}>
              {cart.reduce((sum, item) => sum + item.qty, 0)}
            </span>
          </button>
        </nav>
      </header>

      {/* BRANDED SHOP HERO */}
      <section
        aria-label={`${shop?.name || "Shop"} introduction`}
        style={{
          ...heroBanner,
          position: "relative",
          overflow: "hidden",
          minHeight: 270,
          display: "flex",
          alignItems: "center",
          backgroundImage: shop?.banner
            ? `linear-gradient(90deg, rgba(15,23,42,0.88), rgba(15,23,42,0.48)), url("${shop.banner}")`
            : "linear-gradient(120deg, #064e3b 0%, #0f766e 52%, #0e9488 100%)",
          backgroundSize: "cover",
          backgroundPosition: "center",
          padding: "42px clamp(20px, 5vw, 64px)",
        }}
      >
        <div style={{
          width: "100%",
          maxWidth: 1200,
          margin: "0 auto",
          display: "flex",
          alignItems: "center",
          gap: 22,
          flexWrap: "wrap",
        }}>
          {shop?.logo && (
            <img
              src={shop.logo}
              alt={`${shop.name} logo`}
              style={{
                width: 82,
                height: 82,
                objectFit: "cover",
                borderRadius: 16,
                border: "2px solid rgba(255,255,255,0.65)",
                background: "#fff",
                boxShadow: "0 8px 24px rgba(0,0,0,0.2)",
              }}
            />
          )}
          <div style={{ flex: "1 1 280px", minWidth: 0 }}>
            <span style={{
              display: "inline-block",
              padding: "5px 12px",
              marginBottom: 12,
              borderRadius: 999,
              background: "rgba(255,255,255,0.16)",
              color: "#fff",
              fontSize: 12,
              fontWeight: 700,
              letterSpacing: "0.08em",
              textTransform: "uppercase",
            }}>
              Welcome to our store
            </span>
            <h1 style={{
              color: "#fff",
              fontSize: "clamp(28px, 5vw, 46px)",
              lineHeight: 1.12,
              margin: "0 0 12px",
              fontWeight: 850,
              letterSpacing: "-0.035em",
            }}>
              {shop?.name || "Discover our shop"}
            </h1>
            <p style={{
              color: "rgba(255,255,255,0.92)",
              fontSize: 16,
              lineHeight: 1.65,
              maxWidth: 650,
              margin: "0 0 22px",
            }}>
              {shop?.description || "Discover our products, explore our collection and shop with ease."}
            </p>
            <a
              href="#shop-products"
              style={{
                display: "inline-flex",
                alignItems: "center",
                justifyContent: "center",
                minHeight: 46,
                padding: "11px 22px",
                borderRadius: 9,
                background: "#fff",
                color: "#065f46",
                fontWeight: 800,
                fontSize: 14,
                textDecoration: "none",
                boxShadow: "0 4px 14px rgba(0,0,0,0.16)",
              }}
            >
              Explore products <span aria-hidden="true" style={{ marginLeft: 9 }}>→</span>
            </a>
          </div>
        </div>
      </section>

      {/* EXPANDABLE PRODUCT SEARCH */}
      {searchOpen && (
        <div style={{
          maxWidth: 1200,
          margin: "0 auto",
          padding: "16px 24px 0",
          animation: "dkSearchReveal 180ms ease-out",
        }}>
          <input
            autoFocus
            type="search"
            data-testid="public-shop-search"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Escape") {
                setSearchQuery("");
                setSearchOpen(false);
              }
            }}
            placeholder={`Search products in ${shop?.name || "this shop"}...`}
            aria-label="Search shop products"
            style={{
              width: "100%",
              boxSizing: "border-box",
              minHeight: 48,
              padding: "12px 16px",
              border: "1px solid #cbd5e1",
              borderRadius: 10,
              background: "#fff",
              fontSize: 15,
              outlineColor: "#16a34a",
            }}
          />
        </div>
      )}

      {/* PRODUCTS GRID */}
      <div id="shop-products" style={{ padding: "32px 24px 100px", maxWidth: 1200, margin: "0 auto", scrollMarginTop: 85 }}>
        <h2 style={{ marginTop: 0, color: "#0f172a", fontSize: 22 }}>
          Shop products
        </h2>

        {visibleProducts.length === 0 ? (
          <p style={{ color: "#475569" }}>
            {products.length === 0
              ? "This shop has no products yet."
              : searchQuery.trim()
                ? `No products match "${searchQuery.trim()}". Try another search.`
                : activeCategory !== "all"
                  ? "No products in this category yet."
                  : "No products are available right now."}
          </p>
        ) : (
          <div
            className="dk-public-shop-product-grid"
            data-testid="public-shop-products"
          >
            {visibleProducts.map((p) => {
              const isUB = p.product_type === "unit_based" && (p.selling_units || []).length;
              const isVR = p.product_type === "variant" && (p.variants || []).length;
              const selectedUnit = isUB ? p.selling_units[0] : null;
              const selectedVariant = isVR ? p.variants[0] : null;
              const displayPrice = isUB
                ? selectedUnit?.price
                : isVR
                  ? (selectedVariant?.price ?? p.price)
                  : p.price;
              const availableStock = isUB
                ? Number(p.base_stock_quantity || 0)
                : isVR
                  ? Number(selectedVariant?.stock || 0)
                  : Number(p.stock || 0);

              const inStock = isUB
                ? (p.selling_units || []).some(
                    (unit) =>
                      Number(p.base_stock_quantity || 0) >= Number(unit.quantity || 0)
                  )
                : isVR
                  ? (p.variants || []).some(
                      (variant) => Number(variant.stock || 0) > 0
                    )
                  : availableStock > 0;

              const availableOptionCount = isUB
                ? (p.selling_units || []).filter(
                    (unit) =>
                      Number(p.base_stock_quantity || 0) >= Number(unit.quantity || 0)
                  ).length
                : isVR
                  ? (p.variants || []).filter(
                      (variant) => Number(variant.stock || 0) > 0
                    ).length
                  : 0;
              return (
                <div
                  key={p._id}
                  data-testid={`public-product-${p._id}`}
                  className="dk-card dk-public-shop-product-card"
                  style={cardStyle}
                >
                  <div style={{ position: "relative", borderRadius: 8, overflow: "hidden", background: "#f1f5f9" }}>
                    <ProductImage product={p} alt={p.name} height={180} />
                    {!inStock && (
                      <span style={outOfStockBadge}>Out of stock</span>
                    )}
                  </div>
                  <h3 style={{ margin: "10px 0 4px", fontSize: 15, color: "#0f172a", lineHeight: 1.3 }}>
                    {p.name}
                  </h3>
                  {p.category && (
                    <small style={{ color: "#475569" }}>
                      {categoryLabel(p.category)}
                    </small>
                  )}

                  {(isUB || isVR) && (
                    <small
                      style={{
                        display: "block",
                        marginTop: 6,
                        color: availableOptionCount > 0 ? "#64748b" : "#dc2626",
                        fontWeight: 600,
                      }}
                    >
                      {availableOptionCount > 0
                        ? `${availableOptionCount} option${availableOptionCount === 1 ? "" : "s"} available`
                        : "Out of stock"}
                    </small>
                  )}

                  {!isUB && !isVR && (
                    <small
                      style={{
                        display: "block",
                        marginTop: 6,
                        color: availableStock > 0 ? "#64748b" : "#dc2626",
                        fontWeight: 600,
                      }}
                    >
                      {availableStock > 0
                        ? `${availableStock} remaining`
                        : "Out of stock"}
                    </small>
                  )}

                  <div style={{ color: "#15803d", fontWeight: 800, marginTop: 4, fontSize: 16 }}>
                    {formatKES(displayPrice)}
                  </div>

                  {(isUB || isVR) && (
                    <button
                      type="button"
                      data-testid={`public-choose-option-${p._id}`}
                      disabled={!inStock}
                      onClick={() => setPickerProduct(p)}
                      style={{
                        marginTop: 10,
                        padding: "10px 12px",
                        background: inStock ? "#16a34a" : "#cbd5e1",
                        color: "white",
                        border: "none",
                        borderRadius: 8,
                        cursor: inStock ? "pointer" : "not-allowed",
                        width: "100%",
                        fontWeight: 700,
                        minHeight: 44,
                      }}
                    >
                      {!inStock ? "Sold out" : isUB ? "Choose size" : "Choose option"}
                    </button>
                  )}

                  {!isUB && !isVR && (
                    <button
                      onClick={() => addToCart(p)}
                      disabled={!inStock}
                      data-testid={`public-add-to-cart-${p._id}`}
                      style={{
                        marginTop: 10,
                        padding: "10px 12px",
                        background: inStock ? "#16a34a" : "#cbd5e1",
                        color: "white",
                        border: "none",
                        borderRadius: 8,
                        cursor: inStock ? "pointer" : "not-allowed",
                        width: "100%",
                        fontWeight: 700,
                        minHeight: 44,
                      }}
                    >
                      {inStock ? "Add to cart" : "Sold out"}
                    </button>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>

      {pickerProduct && (
        <PublicProductPickerModal
          product={pickerProduct}
          onClose={() => setPickerProduct(null)}
          onPick={(choice) => {
            addToCart(pickerProduct, choice);
            setPickerProduct(null);
          }}
          formatKES={formatKES}
        />
      )}

      {/* FOOTER — shop information and Dukayko branding */}
      <footer
        style={{
          ...footerStyle,
          textAlign: "left",
          padding: "36px clamp(16px, 4vw, 40px) 20px",
        }}
      >
        <div
          style={{
            width: "100%",
            maxWidth: 1200,
            margin: "0 auto",
          }}
        >
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 190px), 1fr))",
              gap: 28,
            }}
          >
            <section>
              <h3 style={{ color: "#fff", fontSize: 16, margin: "0 0 12px" }}>
                About Us
              </h3>
              {shop?.description && (
                <p style={{ fontSize: 14, lineHeight: 1.7, margin: 0 }}>
                  {shop.description}
                </p>
              )}
            </section>

            <section>
              <h3 style={{ color: "#fff", fontSize: 16, margin: "0 0 12px" }}>
                Location & Contact
              </h3>
              {shop?.address && (
                <p style={{ fontSize: 14, lineHeight: 1.7, margin: "0 0 8px" }}>
                  📍{" "}
                  <a
                    href={
                      shop.latitude && shop.longitude
                        ? `https://www.google.com/maps/search/?api=1&query=${shop.latitude},${shop.longitude}`
                        : `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(shop.address)}`
                    }
                    target="_blank"
                    rel="noreferrer"
                    style={{ color: "#cbd5e1", textDecoration: "none" }}
                  >
                    {shop.address}
                  </a>
                </p>
              )}
              {shop?.phone && (
                <p style={{ fontSize: 14, margin: 0 }}>
                  📞{" "}
                  <a
                    href={`tel:${shop.phone}`}
                    style={{ color: "#cbd5e1", textDecoration: "none" }}
                  >
                    {shop.phone}
                  </a>
                </p>
              )}
            </section>

            {(shop?.facebook_url || shop?.instagram_url || shop?.x_url) && (
              <section>
                <h3 style={{ color: "#fff", fontSize: 16, margin: "0 0 12px" }}>
                  Follow Us
                </h3>
                <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                  {shop?.facebook_url && (
                    <a
                      href={shop.facebook_url}
                      target="_blank"
                      rel="noreferrer"
                      style={{ color: "#cbd5e1", textDecoration: "none", fontSize: 14 }}
                    >
                      Facebook
                    </a>
                  )}
                  {shop?.instagram_url && (
                    <a
                      href={shop.instagram_url}
                      target="_blank"
                      rel="noreferrer"
                      style={{ color: "#cbd5e1", textDecoration: "none", fontSize: 14 }}
                    >
                      Instagram
                    </a>
                  )}
                  {shop?.x_url && (
                    <a
                      href={shop.x_url}
                      target="_blank"
                      rel="noreferrer"
                      style={{ color: "#cbd5e1", textDecoration: "none", fontSize: 14 }}
                    >
                      X
                    </a>
                  )}
                </div>
              </section>
            )}
          </div>

          <div
            style={{
              borderTop: "1px solid #334155",
              marginTop: 28,
              paddingTop: 18,
              textAlign: "center",
              fontSize: 13,
              color: "#94a3b8",
            }}
          >
            Powered by{" "}
            <a
              href="/"
              style={{ color: "#2dd4bf", textDecoration: "none", fontWeight: 700 }}
            >
              Dukayko
            </a>
          </div>
        </div>
      </footer>

      {/* STOREFRONT ACTION PANELS */}
      {activePanel && (
        <div
          onClick={(e) => {
            if (e.target === e.currentTarget) setActivePanel(null);
          }}
          style={{
            position: "fixed",
            inset: 0,
            zIndex: 1000,
            background: "rgba(15,23,42,0.55)",
            display: "flex",
            justifyContent: "center",
            alignItems: "center",
            padding: 16,
          }}
        >
          <section
            role="dialog"
            aria-modal="true"
            aria-label={
              activePanel === "menu" ? "Shop menu" :
              activePanel === "categories" ? "Shop categories" :
              activePanel === "cart" ? "Shopping cart" : "Track your order"
            }
            style={{
              background: "#fff",
              width: "min(480px, 100%)",
              maxHeight: "85vh",
              overflowY: "auto",
              borderRadius: 16,
              padding: 20,
              boxShadow: "0 20px 50px rgba(0,0,0,0.25)",
              color: "#0f172a",
            }}
          >
            <div style={{
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
              marginBottom: 16,
            }}>
              <h2 style={{ margin: 0, fontSize: 20 }}>
                {activePanel === "menu" ? "Shop menu" :
                 activePanel === "categories" ? "Shop categories" :
                 activePanel === "cart" ? "Your shopping cart" : "Track your order"}
              </h2>
              <button
                type="button"
                onClick={() => setActivePanel(null)}
                aria-label="Close panel"
                style={{
                  border: 0,
                  background: "#f1f5f9",
                  borderRadius: 8,
                  width: 36,
                  height: 36,
                  fontSize: 22,
                  cursor: "pointer",
                }}
              >
                ×
              </button>
            </div>

            {activePanel === "menu" && (
              <div style={{ display: "grid", gap: 12 }}>
                <button
                  type="button"
                  onClick={() => setActivePanel("categories")}
                  style={panelCategoryStyle(false)}
                >
                  ☷ Categories
                </button>

                <button
                  type="button"
                  onClick={() => setActivePanel("track")}
                  style={panelCategoryStyle(false)}
                >
                  📦 Track Order
                </button>

                {(shop?.whatsapp_phone || shop?.facebook_url ||
                  shop?.instagram_url || shop?.x_url) && (
                  <div style={{
                    borderTop: "1px solid #e2e8f0",
                    paddingTop: 14,
                    marginTop: 4,
                  }}>
                    <h3 style={{
                      margin: "0 0 10px",
                      fontSize: 13,
                      color: "#64748b",
                      textTransform: "uppercase",
                      letterSpacing: "0.06em",
                    }}>
                      Connect with us
                    </h3>

                    <div style={{
                      display: "flex",
                      flexWrap: "wrap",
                      gap: 8,
                    }}>
                      {shop?.whatsapp_phone && (
                        <a
                          href={`https://wa.me/${String(shop.whatsapp_phone).replace(/\D/g, "")}`}
                          target="_blank"
                          rel="noreferrer"
                          style={socialMenuLinkStyle}
                        >
                          WhatsApp
                        </a>
                      )}

                      {shop?.facebook_url && (
                        <a href={shop.facebook_url} target="_blank"
                          rel="noreferrer" style={socialMenuLinkStyle}>
                          Facebook
                        </a>
                      )}

                      {shop?.instagram_url && (
                        <a href={shop.instagram_url} target="_blank"
                          rel="noreferrer" style={socialMenuLinkStyle}>
                          Instagram
                        </a>
                      )}

                      {shop?.x_url && (
                        <a href={shop.x_url} target="_blank"
                          rel="noreferrer" style={socialMenuLinkStyle}>
                          X
                        </a>
                      )}
                    </div>
                  </div>
                )}
              </div>
            )}

            {activePanel === "categories" && (
              <div style={{ display: "grid", gap: 8 }}>
                <button
                  type="button"
                  onClick={() => {
                    setActiveCategory("all");
                    setActivePanel(null);
                  }}
                  style={panelCategoryStyle(activeCategory === "all")}
                >
                  🏪 All products
                </button>
                {DEFAULT_CATEGORIES.filter((c) =>
                  products.some((product) => product.category === c.value)
                ).map((c) => (
                  <button
                    type="button"
                    key={c.value}
                    onClick={() => {
                      setActiveCategory(c.value);
                      setActivePanel(null);
                    }}
                    style={panelCategoryStyle(activeCategory === c.value)}
                  >
                    {c.label}
                  </button>
                ))}
              </div>
            )}

            {activePanel === "cart" && (
              <div>
                {cart.length === 0 ? (
                  <p style={{ color: "#64748b", textAlign: "center", padding: 24 }}>
                    Your cart is empty. Add some products to get started.
                  </p>
                ) : (
                  <>
                    {cart.map((c) => (
                      <div
                        key={c._lineId || c._id}
                        style={{
                          display: "flex",
                          justifyContent: "space-between",
                          alignItems: "center",
                          gap: 10,
                          padding: "12px 0",
                          borderBottom: "1px solid #e2e8f0",
                        }}
                      >
                        <div style={{ minWidth: 0, flex: 1 }}>
                          <div style={{ fontWeight: 600, fontSize: 14 }}>
                            {c.name}
                          </div>
                          <div style={{ color: "#64748b", fontSize: 12 }}>
                            {formatKES(c.price)} each
                          </div>
                        </div>
                        <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                          <button
                            type="button"
                            onClick={() => changeQty(c._lineId || c._id, -1)}
                            style={qtyBtnStyle}
                            aria-label="Decrease quantity"
                          >−</button>
                          <b>{c.qty}</b>
                          <button
                            type="button"
                            onClick={() => changeQty(c._lineId || c._id, 1)}
                            style={qtyBtnStyle}
                            aria-label="Increase quantity"
                          >+</button>
                          <button
                            type="button"
                            onClick={() => removeFromCart(c._lineId || c._id)}
                            style={{ ...qtyBtnStyle, color: "#dc2626" }}
                            aria-label="Remove item"
                          >×</button>
                        </div>
                      </div>
                    ))}

                    <div style={{
                      display: "flex",
                      justifyContent: "space-between",
                      fontWeight: 800,
                      fontSize: 17,
                      padding: "16px 0",
                    }}>
                      <span>Total</span>
                      <span>{formatKES(cartTotal)}</span>
                    </div>

                    <button
                      type="button"
                      data-testid="public-shop-checkout"
                      onClick={() => {
                        setActivePanel(null);
                        setCheckoutOpen(true);
                        API.post("/api/analytics/track", {
                          event_type: "checkout_start",
                          shop_id: shop?._id,
                          metadata: { items: cart.length, total: cartTotal },
                        }).catch(() => {});
                      }}
                      style={{
                        width: "100%",
                        minHeight: 48,
                        background: "#16a34a",
                        color: "#fff",
                        border: 0,
                        borderRadius: 9,
                        fontWeight: 700,
                        fontSize: 15,
                        cursor: "pointer",
                      }}
                    >
                      Proceed to checkout
                    </button>
                  </>
                )}
              </div>
            )}

            {activePanel === "track" && (
              <div>
                <p style={{ color: "#64748b", fontSize: 14, marginTop: 0 }}>
                  Enter the phone number you used when placing your order.
                </p>
                <input
                  data-testid="track-phone-input"
                  type="tel"
                  inputMode="tel"
                  placeholder="Enter phone number"
                  value={trackPhone}
                  onChange={(e) => {
                    setTrackPhone(e.target.value);
                    if (trackError) setTrackError("");
                  }}
                  onKeyDown={(e) => e.key === "Enter" && lookupOrder()}
                  style={{
                    width: "100%",
                    boxSizing: "border-box",
                    minHeight: 46,
                    padding: 12,
                    border: "1px solid #cbd5e1",
                    borderRadius: 8,
                    fontSize: 15,
                    marginBottom: 10,
                  }}
                />
                {trackError && (
                  <p data-testid="track-order-error" style={{
                    color: "#dc2626",
                    fontSize: 13,
                  }}>
                    {trackError}
                  </p>
                )}
                <button
                  type="button"
                  data-testid="track-order-btn"
                  onClick={lookupOrder}
                  disabled={trackLoading}
                  style={{
                    width: "100%",
                    minHeight: 46,
                    background: "#0f172a",
                    color: "#fff",
                    border: 0,
                    borderRadius: 8,
                    fontWeight: 700,
                    cursor: trackLoading ? "wait" : "pointer",
                  }}
                >
                  {trackLoading ? "Looking up..." : "Find my order"}
                </button>
              </div>
            )}
          </section>
        </div>
      )}

      <CheckoutModal
        open={checkoutOpen}
        onClose={() => setCheckoutOpen(false)}
        slug={slug}
        shop={shop}
        cart={cart}
        onSuccess={() => setCart([])}
      />
    </div>
  );
}

const storeNavStyle = {
  position: "sticky",
  top: 0,
  zIndex: 100,
  display: "flex",
  justifyContent: "space-between",
  alignItems: "center",
  gap: 12,
  flexWrap: "wrap",
  padding: "10px clamp(12px, 3vw, 28px)",
  background: "#ffffff",
  borderBottom: "1px solid #e2e8f0",
  boxShadow: "0 2px 8px rgba(15,23,42,0.05)",
};

const storeBrandStyle = {
  display: "flex",
  alignItems: "center",
  gap: 9,
  minWidth: 0,
  color: "#0f172a",
  textDecoration: "none",
};

const storeNavLogoStyle = {
  width: 40,
  height: 40,
  objectFit: "cover",
  borderRadius: 8,
  flexShrink: 0,
};

const storeNavLogoFallbackStyle = {
  width: 40,
  height: 40,
  display: "grid",
  placeItems: "center",
  flexShrink: 0,
  borderRadius: 8,
  background: "#0f766e",
  color: "#ffffff",
  fontWeight: 800,
  fontSize: 20,
};

const storeNameStyle = {
  fontSize: 16,
  fontWeight: 800,
  whiteSpace: "nowrap",
  overflow: "hidden",
  textOverflow: "ellipsis",
  maxWidth: "min(42vw, 260px)",
};




const panelCategoryStyle = (active) => ({
  width: "100%",
  minHeight: 44,
  padding: "10px 13px",
  textAlign: "left",
  border: active ? "1px solid #0f766e" : "1px solid #e2e8f0",
  borderRadius: 9,
  background: active ? "#0f766e" : "#f8fafc",
  color: active ? "#ffffff" : "#0f172a",
  fontSize: 14,
  fontWeight: 650,
  cursor: "pointer",
});

const socialMenuLinkStyle = {
  display: "inline-flex",
  alignItems: "center",
  justifyContent: "center",
  minHeight: 38,
  padding: "8px 13px",
  border: "1px solid #e2e8f0",
  borderRadius: 999,
  background: "#f8fafc",
  color: "#0f172a",
  fontSize: 13,
  fontWeight: 650,
  textDecoration: "none",
};

const shellStyle = {
  minHeight: "100vh",
  background: "#f8fafc",
  fontFamily: "system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif",
};
const heroBanner = {
  background: "linear-gradient(135deg, #0f766e 0%, #0e9488 50%, #14b8a6 100%)",
  color: "#fff",
  padding: "32px 24px",
  borderBottom: "1px solid rgba(255,255,255,0.08)",
};
const cardStyle = {
  background: "white",
  border: "1px solid #e2e8f0",
  borderRadius: 12,
  padding: 12,
  boxShadow: "0 2px 6px rgba(15,23,42,0.05)",
  transition: "transform 150ms ease, box-shadow 150ms ease",
};
const outOfStockBadge = {
  position: "absolute",
  top: 8,
  left: 8,
  background: "rgba(15,23,42,0.85)",
  color: "#fff",
  fontSize: 11,
  fontWeight: 700,
  padding: "3px 8px",
  borderRadius: 999,
};
const footerStyle = {
  background: "#0f172a",
  color: "#cbd5e1",
  padding: "20px 24px",
  borderTop: "1px solid #1e293b",
  textAlign: "center",
};

const qtyBtnStyle = {
  width: 28,
  height: 28,
  display: "inline-flex",
  alignItems: "center",
  justifyContent: "center",
  background: "#f1f5f9",
  color: "#0f172a",
  border: "1px solid #e2e8f0",
  borderRadius: 6,
  cursor: "pointer",
  fontWeight: 700,
  fontSize: 14,
  padding: 0,
};



function PublicProductPickerModal({ product, onClose, onPick, formatKES }) {
  const isUB =
    product.product_type === "unit_based" &&
    (product.selling_units || []).length > 0;

  const isVR =
    product.product_type === "variant" &&
    (product.variants || []).length > 0;

  const options = isUB
    ? (product.selling_units || []).map((u) => ({
        key: u.label,
        title: u.label,
        subtitle: `${u.quantity} ${u.unit || product.base_unit}`,
        price: Number(u.price || 0),
        available:
          Number(product.base_stock_quantity || 0) >= Number(u.quantity || 0),
        choice: { unit_label: u.label },
      }))
    : isVR
      ? (product.variants || []).map((v) => ({
          key: v.name,
          title: v.name,
          subtitle: `${Number(v.stock || 0)} in stock`,
          price: Number(v.price || product.price || 0),
          available: Number(v.stock || 0) > 0,
          choice: { variant_name: v.name },
        }))
      : [];

  return (
    <div
      data-testid="public-product-picker-modal"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
      style={{
        position: "fixed",
        inset: 0,
        background: "rgba(15,23,42,0.55)",
        display: "flex",
        justifyContent: "center",
        alignItems: "center",
        padding: 16,
        zIndex: 1100,
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label={`Choose ${isUB ? "size" : String(product.variant_label || "option").toLowerCase()}`}
        style={{
          background: "#fff",
          width: "min(420px, 100%)",
          maxHeight: "85vh",
          overflowY: "auto",
          borderRadius: 14,
          padding: 18,
          boxShadow: "0 20px 50px rgba(0,0,0,0.25)",
        }}
      >
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            marginBottom: 12,
          }}
        >
          <h3 style={{ margin: 0, color: "#0f172a" }}>
            Choose {isUB ? "size" : String(product.variant_label || "option").toLowerCase()}
          </h3>
          <button
            type="button"
            onClick={onClose}
            data-testid="public-picker-close"
            aria-label="Close product options"
            style={{
              background: "transparent",
              border: "none",
              fontSize: 24,
              cursor: "pointer",
              color: "#475569",
            }}
          >
            ×
          </button>
        </div>

        <div style={{ marginBottom: 12 }}>
          <b style={{ color: "#0f172a", fontSize: 16 }}>{product.name}</b>
        </div>

        <div style={{ display: "grid", gap: 8 }}>
          {options.map((o) => (
            <button
              type="button"
              key={o.key}
              data-testid={`public-picker-option-${o.key}`}
              disabled={!o.available}
              onClick={() => o.available && onPick(o.choice)}
              style={{
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
                gap: 12,
                padding: "12px 14px",
                background: o.available ? "#f8fafc" : "#f1f5f9",
                border: "1px solid #e2e8f0",
                borderRadius: 10,
                cursor: o.available ? "pointer" : "not-allowed",
                opacity: o.available ? 1 : 0.6,
                textAlign: "left",
              }}
            >
              <span>
                <span style={{ display: "block", fontWeight: 700, color: "#0f172a", fontSize: 15 }}>
                  {o.title}
                </span>
                <span style={{ display: "block", fontSize: 12, color: "#475569", marginTop: 2 }}>
                  {o.subtitle}{!o.available && " · Sold out"}
                </span>
              </span>
              <span style={{ fontWeight: 800, color: "#16a34a", fontSize: 15, whiteSpace: "nowrap" }}>
                {formatKES(o.price)}
              </span>
            </button>
          ))}
        </div>
      </div>
    </div>
  );
}
