import { useEffect, useState } from "react";
import API from "../../../api/client";

export default function StorefrontEditor({ shop, onClose, onSaved }) {
  const [form, setForm] = useState({
    name: "",
    description: "",
    category: "",
    phone: "",
    whatsapp_phone: "",
    address: "",
    facebook_url: "",
    instagram_url: "",
    x_url: "",
  });

  const [logo, setLogo] = useState(null);
  const [banner, setBanner] = useState(null);
  const [logoPreview, setLogoPreview] = useState("");
  const [bannerPreview, setBannerPreview] = useState("");
  const [saving, setSaving] = useState(false);
  const [uploading, setUploading] = useState("");
  const [message, setMessage] = useState("");

  useEffect(() => {
    if (!shop) return;

    setForm({
      name: shop.name || "",
      description: shop.description || "",
      category: shop.category || "",
      phone: shop.phone || shop.contact_phone || "",
      whatsapp_phone: shop.whatsapp_phone || "",
      address: shop.address || "",
      facebook_url: shop.facebook_url || "",
      instagram_url: shop.instagram_url || "",
      x_url: shop.x_url || "",
    });

    setLogo(null);
    setBanner(null);
    setLogoPreview(shop.logo || "");
    setBannerPreview(shop.banner || "");
    setMessage("");
  }, [shop]);

  useEffect(() => {
    if (!logo) return;
    const url = URL.createObjectURL(logo);
    setLogoPreview(url);
    return () => URL.revokeObjectURL(url);
  }, [logo]);

  useEffect(() => {
    if (!banner) return;
    const url = URL.createObjectURL(banner);
    setBannerPreview(url);
    return () => URL.revokeObjectURL(url);
  }, [banner]);

  if (!shop) return null;

  const updateField = (event) => {
    const { name, value } = event.target;
    setForm((current) => ({ ...current, [name]: value }));
  };

  const saveDetails = async (event) => {
    event.preventDefault();
    setMessage("");

    if (!form.name.trim()) {
      setMessage("Please enter your shop name.");
      return;
    }

    if (form.name.length > 120 ||
        form.description.length > 1000 ||
        form.category.length > 80 ||
        form.phone.length > 30 ||
        form.whatsapp_phone.length > 30 ||
        form.address.length > 300 ||
        form.facebook_url.length > 500 ||
        form.instagram_url.length > 500 ||
        form.x_url.length > 500) {
      setMessage("One or more fields exceed the allowed length.");
      return;
    }

    for (const field of ["facebook_url", "instagram_url", "x_url"]) {
      const value = form[field].trim();
      if (value) {
        try {
          const parsed = new URL(value);
          if (!["http:", "https:"].includes(parsed.protocol) || !parsed.hostname) {
            throw new Error("Invalid URL");
          }
        } catch {
          setMessage(`Please enter a valid full URL for ${field.replace("_url", "").replace("_", " ")}.`);
          return;
        }
      }
    }

    setSaving(true);
    try {
      await API.put(
        `/api/owner/shops/${shop._id}/store-profile`,
        {
          name: form.name.trim(),
          description: form.description.trim(),
          category: form.category.trim(),
          phone: form.phone.trim(),
          whatsapp_phone: form.whatsapp_phone.trim(),
          address: form.address.trim(),
          facebook_url: form.facebook_url.trim(),
          instagram_url: form.instagram_url.trim(),
          x_url: form.x_url.trim(),
        }
      );

      setMessage("Storefront details saved successfully.");
      if (onSaved) await onSaved();
    } catch (error) {
      setMessage(
        error?.response?.data?.detail ||
        "Could not save storefront details. Please try again."
      );
    } finally {
      setSaving(false);
    }
  };

  const uploadImage = async (kind) => {
    const file = kind === "logo" ? logo : banner;
    if (!file) {
      setMessage(`Choose a ${kind} image first.`);
      return;
    }

    const allowedTypes = ["image/jpeg", "image/png", "image/webp"];

    if (!allowedTypes.includes(file.type)) {
      setMessage("Use a JPG, PNG, or WebP image.");
      return;
    }

    if (file.size > 5 * 1024 * 1024) {
      setMessage("Images must be 5 MB or smaller.");
      return;
    }

    setUploading(kind);
    setMessage("");

    try {
      const data = new FormData();
      data.append("kind", kind);
      data.append("image", file);

      await API.post(
        `/api/owner/shops/${shop._id}/storefront-image`,
        data,
        {
          headers: {
            "Content-Type": "multipart/form-data",
          },
        }
      );

      setMessage(`${kind === "logo" ? "Logo" : "Banner"} uploaded successfully.`);

      if (kind === "logo") setLogo(null);
      else setBanner(null);

      if (onSaved) await onSaved();
    } catch (error) {
      setMessage(
        error?.response?.data?.detail ||
        `Could not upload ${kind}. Please try again.`
      );
    } finally {
      setUploading("");
    }
  };

  const fieldStyle = {
    width: "100%",
    boxSizing: "border-box",
    padding: "11px 12px",
    border: "1px solid #d1d5db",
    borderRadius: 8,
    fontSize: 14,
    background: "#fff",
  };

  const labelStyle = {
    display: "block",
    fontSize: 13,
    fontWeight: 600,
    marginBottom: 6,
    color: "#374151",
  };

  const panelStyle = {
    background: "#fff",
    border: "1px solid #e5e7eb",
    borderRadius: 10,
    padding: 14,
    minWidth: 0,
  };

  const imagePanel = (kind, preview, file, setFile) => (
    <div style={panelStyle}>
      <label style={labelStyle}>
        {kind === "logo" ? "Shop logo" : "Storefront banner"}
      </label>

      {preview ? (
        <img
          src={preview}
          alt={kind === "logo" ? "Shop logo preview" : "Banner preview"}
          style={{
            width: "100%",
            height: kind === "logo" ? 130 : 150,
            objectFit: "cover",
            borderRadius: 8,
            marginBottom: 10,
            background: "#f3f4f6",
          }}
        />
      ) : (
        <div
          style={{
            height: kind === "logo" ? 130 : 150,
            display: "grid",
            placeItems: "center",
            background: "#f3f4f6",
            borderRadius: 8,
            color: "#6b7280",
            marginBottom: 10,
          }}
        >
          No {kind} uploaded
        </div>
      )}

      <input
        type="file"
        accept="image/jpeg,image/png,image/webp"
        onChange={(event) => setFile(event.target.files?.[0] || null)}
        style={{ width: "100%", fontSize: 12 }}
      />

      <button
        type="button"
        disabled={!file || uploading !== ""}
        onClick={() => uploadImage(kind)}
        style={{
          width: "100%",
          marginTop: 10,
          padding: 10,
          border: 0,
          borderRadius: 8,
          background: "#0f766e",
          color: "#fff",
          fontWeight: 600,
          cursor: !file || uploading ? "not-allowed" : "pointer",
          opacity: !file || uploading ? 0.6 : 1,
        }}
      >
        {uploading === kind ? "Uploading..." : `Upload ${kind}`}
      </button>
    </div>
  );

  return (
    <div
      onMouseDown={(event) => {
        if (event.target === event.currentTarget && !saving && !uploading) {
          onClose?.();
        }
      }}
      style={{
        position: "fixed",
        inset: 0,
        zIndex: 1000,
        background: "rgba(15, 23, 42, 0.65)",
        display: "flex",
        justifyContent: "center",
        alignItems: "center",
        padding: 12,
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="storefront-editor-title"
        style={{
          width: "100%",
          maxWidth: 760,
          maxHeight: "92vh",
          overflowY: "auto",
          background: "#f9fafb",
          borderRadius: 14,
          padding: 20,
          boxSizing: "border-box",
        }}
      >
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            gap: 12,
            marginBottom: 18,
          }}
        >
          <div>
            <h2 id="storefront-editor-title" style={{ margin: 0, fontSize: 20 }}>
              Edit public storefront
            </h2>
            <p style={{ margin: "5px 0 0", color: "#6b7280", fontSize: 13 }}>
              Customize how customers see your shop.
            </p>
          </div>

          <button
            type="button"
            onClick={onClose}
            disabled={saving || !!uploading}
            aria-label="Close editor"
            style={{
              border: 0,
              background: "#e5e7eb",
              borderRadius: 8,
              padding: "8px 12px",
              cursor: "pointer",
            }}
          >
            Close
          </button>
        </div>

        <form onSubmit={saveDetails}>
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(auto-fit, minmax(230px, 1fr))",
              gap: 14,
              marginBottom: 18,
            }}
          >
            {imagePanel("logo", logoPreview, logo, setLogo)}
            {imagePanel("banner", bannerPreview, banner, setBanner)}
          </div>

          <div style={{ display: "grid", gap: 14 }}>
            <div>
              <label style={labelStyle}>Shop name *</label>
              <input
                name="name"
                value={form.name}
                onChange={updateField}
                maxLength={120}
                required
                style={fieldStyle}
              />
            </div>

            <div>
              <label style={labelStyle}>Description</label>
              <textarea
                name="description"
                value={form.description}
                onChange={updateField}
                maxLength={1000}
                rows={3}
                style={{ ...fieldStyle, resize: "vertical" }}
              />
            </div>

            <div>
              <label style={labelStyle}>Shop category</label>
              <input
                name="category"
                value={form.category}
                onChange={updateField}
                maxLength={80}
                placeholder="e.g. Electronics, Fashion, Groceries"
                style={fieldStyle}
              />
            </div>

            <div
              style={{
                display: "grid",
                gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))",
                gap: 14,
              }}
            >
              <div>
                <label style={labelStyle}>Shop phone number</label>
                <input
                  name="phone"
                  value={form.phone}
                  onChange={updateField}
                  maxLength={30}
                  style={fieldStyle}
                />
              </div>

              <div>
                <label style={labelStyle}>WhatsApp number</label>
                <input
                  name="whatsapp_phone"
                  value={form.whatsapp_phone}
                  onChange={updateField}
                  maxLength={30}
                  placeholder="e.g. 0712345678"
                  style={fieldStyle}
                />
              </div>
            </div>

            <div>
              <label style={labelStyle}>Shop address</label>
              <textarea
                name="address"
                value={form.address}
                onChange={updateField}
                maxLength={300}
                rows={2}
                style={{ ...fieldStyle, resize: "vertical" }}
              />
            </div>

            <div style={{ marginTop: 18 }}>
              <h3 style={{ margin: "0 0 6px", fontSize: 15 }}>Social media links</h3>
              <p style={{ margin: "0 0 12px", color: "#64748b", fontSize: 12 }}>
                Add your shop social profile URLs. Leave unused platforms blank.
              </p>
              <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))", gap: 14 }}>
                <div>
                  <label style={labelStyle}>Facebook URL</label>
                  <input name="facebook_url" type="url" value={form.facebook_url} onChange={updateField} maxLength={500} placeholder="https://facebook.com/yourshop" style={fieldStyle} />
                </div>
                <div>
                  <label style={labelStyle}>Instagram URL</label>
                  <input name="instagram_url" type="url" value={form.instagram_url} onChange={updateField} maxLength={500} placeholder="https://instagram.com/yourshop" style={fieldStyle} />
                </div>
                <div>
                  <label style={labelStyle}>X URL</label>
                  <input name="x_url" type="url" value={form.x_url} onChange={updateField} maxLength={500} placeholder="https://x.com/yourshop" style={fieldStyle} />
                </div>
              </div>
            </div>
          </div>

          {message && (
            <div
              role="status"
              style={{
                marginTop: 14,
                padding: 11,
                borderRadius: 8,
                background: "#ecfdf5",
                color: "#065f46",
                fontSize: 13,
              }}
            >
              {message}
            </div>
          )}

          <div
            style={{
              display: "flex",
              justifyContent: "flex-end",
              flexWrap: "wrap",
              gap: 10,
              marginTop: 20,
            }}
          >
            <button
              type="button"
              onClick={onClose}
              disabled={saving || !!uploading}
              style={{
                padding: "11px 16px",
                border: "1px solid #d1d5db",
                borderRadius: 8,
                background: "#fff",
                cursor: "pointer",
              }}
            >
              Cancel
            </button>

            <button
              type="submit"
              disabled={saving || !!uploading}
              style={{
                padding: "11px 18px",
                border: 0,
                borderRadius: 8,
                background: "#0f766e",
                color: "#fff",
                fontWeight: 700,
                cursor: "pointer",
                opacity: saving || uploading ? 0.6 : 1,
              }}
            >
              {saving ? "Saving..." : "Save storefront details"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
