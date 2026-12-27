import { useEffect, useState, useCallback } from "react";
import API from "../api/client";

/**
 * CreditorsPanel — debt ledger UI used in Owner sidebar + POS modal.
 *
 *   • Lists credits (open + paid) scoped by tenant
 *   • Add existing debt (manual import from paper books)
 *   • Record payment with method selector (cash / m-pesa / manual)
 *   • Send M-Pesa STK push to debtor — auto-deducts on Daraja success
 *   • View transaction history per credit
 */
export default function CreditorsPanel({ shopId, allShops = [], onClose }) {
  const [credits, setCredits] = useState([]);
  const [loading, setLoading] = useState(true);
  const [busyId, setBusyId] = useState("");
  const [scopeShopId, setScopeShopId] = useState(shopId || "");
  const [filter, setFilter] = useState("open"); // open | paid | all
  const [showAdd, setShowAdd] = useState(false);
  const [historyFor, setHistoryFor] = useState(null);
  const [millCardsFor, setMillCardsFor] = useState(null);
  const [statementFor, setStatementFor] = useState(null);
  const [remindersEnabled, setRemindersEnabled] = useState(false);
  const [settingsBusy, setSettingsBusy] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const params = new URLSearchParams();
      if (scopeShopId) params.set("shop_id", scopeShopId);
      params.set("status", filter);
      const res = await API.get(`/api/credits?${params.toString()}`);
      setCredits(Array.isArray(res.data) ? res.data : []);
    } catch (err) {
      console.error("Failed to load credits", err);
      setCredits([]);
    } finally {
      setLoading(false);
    }
  }, [scopeShopId, filter]);

  useEffect(() => { load(); }, [load]);

  useEffect(() => {
    if (!scopeShopId) {
      setRemindersEnabled(false);
      return;
    }
    let cancelled = false;
    API.get(`/api/credit-statements/shop/${scopeShopId}/settings`)
      .then((res) => { if (!cancelled) setRemindersEnabled(res.data?.enabled === true); })
      .catch(() => { if (!cancelled) setRemindersEnabled(false); });
    return () => { cancelled = true; };
  }, [scopeShopId]);

  const toggleReminders = async () => {
    if (!scopeShopId) return alert("Select one shop to configure reminders.");
    setSettingsBusy(true);
    try {
      const res = await API.put(`/api/credit-statements/shop/${scopeShopId}/settings`, {
        enabled: !remindersEnabled,
      });
      setRemindersEnabled(res.data?.enabled === true);
    } catch (err) {
      alert(err?.response?.data?.detail || "Could not update reminder settings.");
    } finally {
      setSettingsBusy(false);
    }
  };

  const recordPayment = async (c) => {
    const method = window.prompt(
      `Record payment for ${c.customer_name || c.name} (owes KES ${(c.balance || 0).toLocaleString()})\n\nType payment method:\n  cash\n  mpesa\n  manual`,
      "cash",
    );
    if (method === null) return;
    const m = (method || "").toLowerCase().trim();
    if (!["cash", "mpesa", "manual"].includes(m)) {
      return alert("Method must be cash, mpesa, or manual.");
    }
    if (m === "mpesa") {
      return sendStk(c);
    }
    const raw = window.prompt(
      `Amount in KES (max ${c.balance || 0}):`,
      String(c.balance || 0),
    );
    if (raw === null) return;
    const amount = Number(raw);
    if (!Number.isFinite(amount) || amount <= 0) {
      return alert("Enter a valid amount > 0.");
    }
    setBusyId(c._id);
    try {
      await API.post(`/api/credits/${c._id}/repay`, { amount, method: m });
      await load();
    } catch (err) {
      alert(err?.response?.data?.detail || "Failed to record payment");
    } finally {
      setBusyId("");
    }
  };

  const sendStk = async (c) => {
    const phone = c.phone || window.prompt("Customer phone (254…):", "");
    if (!phone) return alert("Phone is required for M-Pesa STK.");
    const raw = window.prompt(
      `Send M-Pesa prompt to ${phone}\nAmount in KES (max ${c.balance || 0}):`,
      String(c.balance || 0),
    );
    if (raw === null) return;
    const amount = Number(raw);
    if (!Number.isFinite(amount) || amount <= 0) {
      return alert("Enter a valid amount > 0.");
    }
    setBusyId(c._id);
    try {
      const res = await API.post(`/api/credits/${c._id}/repay-stk`, {
        amount,
        phone,
      });
      alert(
        `M-Pesa prompt sent to ${phone} for KES ${amount}.\nReference: ${res.data.reference}\nBalance updates after the customer enters their PIN.`,
      );
      await load();
    } catch (err) {
      alert(err?.response?.data?.detail || "Failed to send STK push");
    } finally {
      setBusyId("");
    }
  };

  const totalOwed = credits.reduce((s, c) => s + (c.balance || 0), 0);

  return (
    <div data-testid="creditors-panel">
      <div style={headerRow}>
        <h2 style={{ margin: 0 }}>💳 Credit ledger</h2>
        <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
          {allShops.length > 1 && (
            <select
              data-testid="creditors-shop-select"
              value={scopeShopId}
              onChange={(e) => setScopeShopId(e.target.value)}
              style={selectInput}
            >
              <option value="">All shops</option>
              {allShops.map((s) => (
                <option key={s._id} value={s._id}>{s.name || s._id}</option>
              ))}
            </select>
          )}
          <select
            data-testid="creditors-status-filter"
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
            style={selectInput}
          >
            <option value="open">Open</option>
            <option value="paid">Paid</option>
            <option value="all">All</option>
          </select>
          <button
            onClick={() => setShowAdd(true)}
            data-testid="creditors-add-existing"
            style={btn("#0f766e")}
          >
            ➕ Add Existing Debt
          </button>
          {onClose && (
            <button onClick={onClose} data-testid="creditors-close" style={btn("#0f172a")}>
              Close
            </button>
          )}
        </div>
      </div>

      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, flexWrap: "wrap", marginBottom: 12, padding: 10, background: "#eff6ff", borderRadius: 8 }}>
        <div style={{ fontSize: 13 }}>
          <b>14-day statement reminders</b>
          <div style={{ color: "#475569" }}>Creates an in-app reminder for the owner to review and share. WhatsApp is never sent automatically.</div>
        </div>
        <button
          type="button"
          onClick={toggleReminders}
          disabled={settingsBusy || !scopeShopId}
          style={btn(remindersEnabled ? "#15803d" : "#475569", settingsBusy || !scopeShopId)}
          data-testid="credit-reminders-toggle"
        >
          {settingsBusy ? "Saving…" : remindersEnabled ? "Enabled · Turn off" : "Turn on"}
        </button>
      </div>

      <div style={summaryStrip}>
        Total outstanding · <span style={{ color: "#b45309" }}>KES {totalOwed.toLocaleString()}</span>
        <span style={{ marginLeft: 16, color: "#475569", fontWeight: 400 }}>
          {credits.length} {filter === "all" ? "credit" : filter} record{credits.length === 1 ? "" : "s"}
        </span>
      </div>

      {loading ? (
        <p>Loading…</p>
      ) : credits.length === 0 ? (
        <p style={{ color: "#64748b" }}>
          No {filter === "all" ? "" : filter} credits.{" "}
          <span style={{ color: "#0f766e" }}>Click ➕ Add Existing Debt</span> to import from your book.
        </p>
      ) : (
        <div style={{ display: "grid", gap: 10 }}>
          {credits.map((c) => (
            <div key={c._id} data-testid={`creditor-row-${c._id}`} style={cardRow}>
              <div style={{ minWidth: 0, flex: 1 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  <span style={{ fontWeight: 700, color: "#0f172a" }}>
                    {c.customer_name || c.name}
                  </span>
                  <StatusBadge status={c.status} />
                  {c.source === "manual_import" && (
                    <span style={tag("#fef3c7", "#92400e")}>📒 Imported</span>
                  )}
                </div>
                <div style={{ fontSize: 12, color: "#475569" }}>
                  {c.phone ? `📞 ${c.phone}` : "no phone"}
                  {c.notes ? ` · ${c.notes}` : ""}
                </div>
                <div style={{ fontSize: 12, color: "#64748b", marginTop: 4 }}>
                  Total KES {(c.total_amount || 0).toLocaleString()} · Paid KES{" "}
                  {(c.amount_paid || 0).toLocaleString()}
                </div>
              </div>
              <div style={balanceCell(c.balance)}>
                KES {(c.balance || 0).toLocaleString()}
              </div>
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap", justifyContent: "flex-end" }}>
                <button
                  onClick={() => recordPayment(c)}
                  disabled={busyId === c._id || c.status === "paid"}
                  data-testid={`creditor-${c._id}-record-payment`}
                  style={btn("#16a34a", busyId === c._id || c.status === "paid")}
                >
                  💰 Record Payment
                </button>
                <button
                  onClick={() => setHistoryFor(c)}
                  data-testid={`creditor-${c._id}-history`}
                  style={btn("#475569")}
                >
                  🕓 History
                </button>
                <button
                  onClick={() => setStatementFor(c)}
                  data-testid={`creditor-${c._id}-statement`}
                  style={btn("#2563eb")}
                  disabled={(c.balance || 0) <= 0}
                >
                  📄 Statement / WhatsApp
                </button>
                <button
                  onClick={() => setMillCardsFor(c)}
                  data-testid={`creditor-${c._id}-accept-mill-cards`}
                  style={btn("#0f766e")}
                  disabled={!c.shop_id}
                >
                  🪪 Accept Mill Cards
                </button>
              </div>
            </div>
          ))}
        </div>
      )}

      {showAdd && (
        <AddExistingDebtModal
          shopId={scopeShopId || shopId}
          allShops={allShops}
          onClose={() => setShowAdd(false)}
          onSaved={() => { setShowAdd(false); load(); }}
        />
      )}

      {historyFor && (
        <HistoryModal
          credit={historyFor}
          onClose={() => setHistoryFor(null)}
        />
      )}
      {statementFor && (
        <StatementModal
          credit={statementFor}
          onClose={() => setStatementFor(null)}
        />
      )}
      {millCardsFor && (
        <MillCardsModal
          credit={millCardsFor}
          onClose={() => setMillCardsFor(null)}
          onAccepted={() => {
            setMillCardsFor(null);
            load();
          }}
        />
      )}
    </div>
  );
}


function StatementModal({ credit, onClose }) {
  const [statement, setStatement] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const res = await API.get(`/api/credit-statements/${credit._id}`);
        if (!cancelled) setStatement(res.data);
      } catch (err) {
        if (!cancelled) setError(err?.response?.data?.detail || "Could not load statement.");
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => { cancelled = true; };
  }, [credit._id]);

  const openWhatsApp = async () => {
    if (!statement?.whatsapp_url) return;
    // Open synchronously during the click so popup blockers allow the tab.
    const whatsappWindow = window.open("about:blank", "_blank");
    if (!whatsappWindow) {
      alert("Your browser blocked the WhatsApp tab. Allow pop-ups for Dukani and try again.");
      return;
    }
    whatsappWindow.opener = null;
    try {
      await API.post(`/api/credit-statements/${credit._id}/prepared`);
      whatsappWindow.location.href = statement.whatsapp_url;
    } catch (err) {
      whatsappWindow.close();
      alert(err?.response?.data?.detail || "Could not prepare statement.");
    }
  };

  return (
    <Modal onClose={onClose} title="📄 Customer credit statement">
      {loading ? <p>Loading statement…</p> : error ? (
        <p style={{ color: "#b91c1c" }}>{error}</p>
      ) : statement ? (
        <>
          <div style={{ padding: 12, background: "#f8fafc", borderRadius: 8, marginBottom: 12 }}>
            <b>{statement.customer_name}</b>
            <div>{statement.shop_name}</div>
            <div style={{ marginTop: 8, color: "#475569" }}>Outstanding balance</div>
            <div style={{ fontSize: 24, fontWeight: 800 }}>KES {Number(statement.balance).toLocaleString()}</div>
            <div style={{ fontSize: 12, color: "#64748b" }}>As of {statement.as_of?.slice(0, 10)}</div>
          </div>
          <div style={{ marginBottom: 14 }}>
            <b style={{ fontSize: 14 }}>Debt account activity</b>
            <p style={{ margin: "4px 0 8px", color: "#64748b", fontSize: 12 }}>Purchases charged to debt, repayments and adjustments that change the amount owed.</p>
            {!statement.debt_transactions?.length ? (
              <p style={{ color: "#64748b", fontSize: 13 }}>No debt transaction details recorded. Older activity may not have been captured in the ledger.</p>
            ) : (
              <div style={{ maxHeight: 300, overflowY: "auto", marginTop: 6, display: "grid", gap: 8 }}>
                {statement.debt_transactions.map((row) => {
                  const amount = Number(row.signed_amount || 0);
                  const isPayment = amount < 0;
                  return (
                    <div key={row.id} style={{ borderBottom: "1px solid #e2e8f0", padding: "8px 2px", fontSize: 12 }}>
                      <div style={{ display: "flex", justifyContent: "space-between", gap: 10 }}>
                        <div style={{ minWidth: 0 }}>
                          <b>{isPayment ? "Payment" : row.type === "credit_purchase" ? "Credit purchase" : "Credit added"}</b>
                          <div style={{ color: "#64748b" }}>{row.date?.slice(0, 10) || "Date unavailable"}{row.description ? ` · ${row.description}` : ""}{row.receipt_number ? ` · Receipt ${row.receipt_number}` : ""}</div>
                        </div>
                        <b style={{ whiteSpace: "nowrap", color: isPayment ? "#15803d" : "#b91c1c" }}>{isPayment ? "−" : "+"}KES {Math.abs(amount).toLocaleString()}</b>
                      </div>
                      {row.items?.length > 0 && (
                        <div style={{ marginTop: 6, paddingLeft: 8, color: "#475569" }}>
                          {row.items.map((item, index) => <div key={item.product_id || index}>{item.name || "Item"} × {item.qty || item.quantity || 1} — KES {Number(item.subtotal || 0).toLocaleString()}</div>)}
                        </div>
                      )}
                      {row.running_balance !== undefined && <div style={{ marginTop: 4, color: "#64748b" }}>Recorded running balance: KES {Number(row.running_balance).toLocaleString()}</div>}
                    </div>
                  );
                })}
              </div>
            )}
          </div>
          <div style={{ marginBottom: 14 }}>
            <b style={{ fontSize: 14 }}>Other account-funded purchases</b>
            <p style={{ margin: "4px 0 8px", color: "#64748b", fontSize: 12 }}>Paid using stored customer cash/M-Pesa or Mill Card value. These amounts are not added to the debt balance.</p>
            {!statement.other_account_purchases?.length ? (
              <p style={{ color: "#64748b", fontSize: 13 }}>No separate account-funded purchases recorded.</p>
            ) : (
              <div style={{ maxHeight: 220, overflowY: "auto", display: "grid", gap: 8 }}>
                {statement.other_account_purchases.map((purchase) => (
                  <div key={purchase.id} style={{ borderBottom: "1px solid #e2e8f0", padding: "8px 2px", fontSize: 12 }}>
                    <b>{purchase.date?.slice(0, 10) || "Date unavailable"}{purchase.receipt_number ? ` · Receipt ${purchase.receipt_number}` : ""}</b>
                    <div>Purchase total: KES {Number(purchase.sale_total || 0).toLocaleString()}</div>
                    {purchase.items?.map((item, index) => <div key={item.product_id || index} style={{ color: "#475569" }}>{item.name || "Item"} × {item.qty || item.quantity || 1} — KES {Number(item.subtotal || 0).toLocaleString()}</div>)}
                    {Number(purchase.customer_balance_used) > 0 && <div>Stored cash/M-Pesa used: KES {Number(purchase.customer_balance_used).toLocaleString()}</div>}
                    {Number(purchase.mill_card_balance_used) > 0 && <div>Mill Card value used: KES {Number(purchase.mill_card_balance_used).toLocaleString()}</div>}
                    {Number(purchase.debt_added) > 0 && <div>Added to debt: KES {Number(purchase.debt_added).toLocaleString()}</div>}
                  </div>
                ))}
              </div>
            )}
          </div>
          <div style={{ whiteSpace: "pre-wrap", border: "1px solid #e2e8f0", borderRadius: 8, padding: 12, fontSize: 13 }}>
            {statement.message}
          </div>
          <p style={{ fontSize: 12, color: "#64748b" }}>
            WhatsApp opens with this message ready. Review it and press Send yourself. Dukani cannot confirm delivery.
          </p>
          <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
            <button onClick={onClose} style={btn("#475569")}>Close</button>
            <button onClick={openWhatsApp} style={btn("#15803d")}>Open WhatsApp</button>
          </div>
        </>
      ) : null}
    </Modal>
  );
}

function StatusBadge({ status }) {
  const map = {
    paid: { bg: "#dcfce7", color: "#166534", text: "✅ PAID" },
    open: { bg: "#fee2e2", color: "#991b1b", text: "OPEN" },
  };
  const s = map[status] || map.open;
  return (
    <span style={{ background: s.bg, color: s.color, fontSize: 11, fontWeight: 800, padding: "2px 8px", borderRadius: 999 }}>
      {s.text}
    </span>
  );
}

function AddExistingDebtModal({ shopId, allShops, onClose, onSaved }) {
  const [form, setForm] = useState({
    customer_name: "",
    phone: "",
    total_amount: "",
    amount_paid: "",
    notes: "",
    shop_id: shopId || (allShops[0] || {})._id || "",
  });
  const [saving, setSaving] = useState(false);

  const submit = async () => {
    if (!form.customer_name.trim()) return alert("Customer name required");
    if (!form.shop_id) return alert("Pick a shop");
    const total = Number(form.total_amount);
    const paid = Number(form.amount_paid || 0);
    if (!Number.isFinite(total) || total <= 0) return alert("Total amount must be > 0");
    if (paid < 0) return alert("Already-paid amount cannot be negative");
    if (paid > total) return alert("Already-paid cannot exceed total");
    setSaving(true);
    try {
      await API.post("/api/credits/manual-create", {
        customer_name: form.customer_name.trim(),
        phone: (form.phone || "").trim() || null,
        total_amount: total,
        amount_paid: paid,
        notes: (form.notes || "").trim() || null,
        shop_id: form.shop_id,
      });
      onSaved();
    } catch (err) {
      alert(err?.response?.data?.detail || "Failed to add debt");
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal onClose={onClose} title="➕ Add existing debt (from your book)">
      {allShops.length > 1 && (
        <Field label="Shop">
          <select
            value={form.shop_id}
            onChange={(e) => setForm({ ...form, shop_id: e.target.value })}
            style={textInput}
          >
            {allShops.map((s) => <option key={s._id} value={s._id}>{s.name || s._id}</option>)}
          </select>
        </Field>
      )}
      <Field label="Customer name *">
        <input
          data-testid="add-debt-name"
          value={form.customer_name}
          onChange={(e) => setForm({ ...form, customer_name: e.target.value })}
          placeholder="e.g. Mama Njeri"
          style={textInput}
        />
      </Field>
      <Field label="Phone (optional)">
        <input
          data-testid="add-debt-phone"
          value={form.phone}
          onChange={(e) => setForm({ ...form, phone: e.target.value })}
          placeholder="2547…"
          style={textInput}
        />
      </Field>
      <Field label="Total amount owed (KES) *">
        <input
          data-testid="add-debt-total"
          type="number"
          min="0"
          value={form.total_amount}
          onChange={(e) => setForm({ ...form, total_amount: e.target.value })}
          style={textInput}
        />
      </Field>
      <Field label="Already paid (KES)">
        <input
          data-testid="add-debt-paid"
          type="number"
          min="0"
          value={form.amount_paid}
          onChange={(e) => setForm({ ...form, amount_paid: e.target.value })}
          placeholder="0"
          style={textInput}
        />
      </Field>
      <Field label="Notes">
        <textarea
          data-testid="add-debt-notes"
          value={form.notes}
          onChange={(e) => setForm({ ...form, notes: e.target.value })}
          rows={2}
          placeholder="e.g. 1 bag of maize flour"
          style={{ ...textInput, resize: "vertical" }}
        />
      </Field>
      <div style={{ display: "flex", gap: 8, justifyContent: "flex-end", marginTop: 14 }}>
        <button onClick={onClose} style={btn("#475569")}>Cancel</button>
        <button
          onClick={submit}
          disabled={saving}
          data-testid="add-debt-submit"
          style={btn("#16a34a", saving)}
        >
          {saving ? "Saving…" : "Save debt"}
        </button>
      </div>
    </Modal>
  );
}

function MillCardsModal({ credit, onClose, onAccepted }) {
  const [settings, setSettings] = useState(null);
  const [settingsLoading, setSettingsLoading] = useState(true);
  const [settingsError, setSettingsError] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [rows, setRows] = useState([
    { serial_number: "", issue_date: new Date().toISOString().slice(0, 10) },
  ]);

  useEffect(() => {
    let cancelled = false;

    (async () => {
      try {
        const res = await API.get(
          `/api/shop/${credit.shop_id}/mill-card-settings`
        );
        if (!cancelled) setSettings(res.data);
      } catch (err) {
        if (!cancelled) {
          setSettingsError(
            err?.response?.data?.detail || "Could not load Mill Card settings."
          );
        }
      } finally {
        if (!cancelled) setSettingsLoading(false);
      }
    })();

    return () => { cancelled = true; };
  }, [credit.shop_id]);

  const updateRow = (index, field, value) => {
    setRows((current) =>
      current.map((row, i) =>
        i === index ? { ...row, [field]: value } : row
      )
    );
  };

  const addRow = () => {
    setRows((current) => [
      ...current,
      { serial_number: "", issue_date: new Date().toISOString().slice(0, 10) },
    ]);
  };

  const removeRow = (index) => {
    setRows((current) => current.filter((_, i) => i !== index));
  };

  const cardValue = Number(settings?.card_value);
  const cashPayout = Number(settings?.cash_payout);

  const submit = async (event) => {
    event.preventDefault();

    if (!settings?.enabled) {
      return alert("Mill Cards are not enabled for this shop.");
    }

    if (
      !Number.isFinite(cardValue) || cardValue <= 0 ||
      !Number.isFinite(cashPayout) || cashPayout < 0
    ) {
      return alert("The shop's Mill Card settings are invalid.");
    }

    const cards = rows.map((row) => ({
      serial_number: row.serial_number.trim().toUpperCase(),
      issue_date: row.issue_date,
    }));

    if (cards.some((card) => !card.serial_number || !card.issue_date)) {
      return alert("Enter a serial number and issue date for every card.");
    }

    if (cards.some((card) => !/^\d{4}-\d{2}-\d{2}$/.test(card.issue_date))) {
      return alert("Enter valid issue dates for all cards.");
    }

    const serials = cards.map((card) => card.serial_number);
    if (new Set(serials).size !== serials.length) {
      return alert("A serial number appears more than once in this batch.");
    }

    const totalFaceValue = cards.length * cardValue;
    const totalConfiguredPayout = cards.length * cashPayout;

    const confirmed = window.confirm(
      `Accept ${cards.length} Mill Card(s) from ${credit.customer_name || credit.name}?\n\n` +
      `Total face value: KES ${totalFaceValue.toLocaleString()}\n` +
      `Configured cash payout: KES ${totalConfiguredPayout.toLocaleString()}\n\n` +
      `This records card acceptance. It does NOT confirm that cash has been paid.`
    );

    if (!confirmed) return;

    setSubmitting(true);
    try {
      const res = await API.post(
        `/api/credits/${credit._id}/accept-mill-cards`,
        { cards }
      );

      const result = res.data || {};
      const deadline = result.submission_deadline
        ? new Date(result.submission_deadline).toLocaleString("en-KE", { timeZone: "Africa/Nairobi" })
        : "See accepted batch details";

      alert(
        `Mill Cards accepted successfully.\n\n` +
        `Cards: ${cards.length}\n` +
        `Face value: KES ${totalFaceValue.toLocaleString()}\n` +
        `Batch: ${result.batch_id || "Accepted"}\n` +
        `Submission deadline: ${deadline}\n\n` +
        `Configured cash payout is not a payment confirmation.`
      );

      onAccepted();
    } catch (err) {
      alert(
        err?.response?.data?.detail ||
        "Failed to accept Mill Cards. Check the serial numbers and try again."
      );
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Modal
      onClose={submitting ? () => {} : onClose}
      title={`🪪 Accept Mill Cards — ${credit.customer_name || credit.name}`}
    >
      {settingsLoading ? (
        <p>Loading shop Mill Card settings…</p>
      ) : settingsError ? (
        <p style={{ color: "#b91c1c" }}>{settingsError}</p>
      ) : !settings?.enabled ? (
        <p style={{ color: "#b91c1c" }}>
          Mill Cards are disabled for this shop.
        </p>
      ) : (
        <form onSubmit={submit}>
          <div style={{
            background: "#f0fdfa",
            border: "1px solid #99f6e4",
            borderRadius: 8,
            padding: 12,
            marginBottom: 14,
            fontSize: 13,
          }}>
            <div>Face value per card: <b>KES {cardValue.toLocaleString()}</b></div>
            <div>Configured cash payout per card: <b>KES {cashPayout.toLocaleString()}</b></div>
            <div style={{ color: "#0f766e", marginTop: 5 }}>
              Card value is applied to outstanding debt first, then customer balance.
            </div>
          </div>

          <div style={{ display: "grid", gap: 12 }}>
            {rows.map((row, index) => (
              <div
                key={index}
                style={{
                  border: "1px solid #e2e8f0",
                  borderRadius: 8,
                  padding: 10,
                }}
              >
                <div style={{
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                  marginBottom: 8,
                }}>
                  <b style={{ fontSize: 13 }}>Card {index + 1}</b>
                  {rows.length > 1 && (
                    <button
                      type="button"
                      onClick={() => removeRow(index)}
                      style={btn("#b91c1c")}
                    >
                      Remove
                    </button>
                  )}
                </div>

                <Field label="Physical card serial number">
                  <input
                    required
                    value={row.serial_number}
                    onChange={(e) =>
                      updateRow(index, "serial_number", e.target.value)
                    }
                    placeholder="e.g. MC001"
                    style={textInput}
                    autoComplete="off"
                  />
                </Field>

                <Field label="Card issue date">
                  <input
                    required
                    type="date"
                    value={row.issue_date}
                    onChange={(e) =>
                      updateRow(index, "issue_date", e.target.value)
                    }
                    style={textInput}
                  />
                </Field>
              </div>
            ))}
          </div>

          <button
            type="button"
            onClick={addRow}
            style={{ ...btn("#475569"), marginTop: 10 }}
          >
            + Add another card
          </button>

          <div style={{
            marginTop: 14,
            padding: 10,
            background: "#f8fafc",
            borderRadius: 8,
            fontSize: 13,
          }}>
            <b>{rows.length} card(s)</b>
            <div>Total face value: KES {(rows.length * cardValue).toLocaleString()}</div>
            <div>Configured payout: KES {(rows.length * cashPayout).toLocaleString()}</div>
          </div>

          <p style={{ fontSize: 12, color: "#92400e", marginTop: 12 }}>
            Acceptance transfers responsibility for submitting the physical
            cards to the shop. This form does not record an actual cash payout.
          </p>

          <div style={{
            display: "flex",
            justifyContent: "flex-end",
            gap: 8,
            marginTop: 16,
          }}>
            <button
              type="button"
              onClick={onClose}
              disabled={submitting}
              style={btn("#64748b", submitting)}
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={submitting}
              style={btn("#0f766e", submitting)}
            >
              {submitting ? "Accepting…" : "Confirm Card Acceptance"}
            </button>
          </div>
        </form>
      )}
    </Modal>
  );
}
function HistoryModal({ credit, onClose }) {
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    let cancel = false;
    (async () => {
      try {
        const res = await API.get(`/api/credits/${credit._id}/transactions`);
        if (!cancel) setRows(Array.isArray(res.data) ? res.data : []);
      } catch {
        if (!cancel) setRows([]);
      } finally {
        if (!cancel) setLoading(false);
      }
    })();
    return () => { cancel = true; };
  }, [credit._id]);

  return (
    <Modal onClose={onClose} title={`🕓 ${credit.customer_name || credit.name}`}>
      <div style={{ fontSize: 13, color: "#475569", marginBottom: 12 }}>
        Total KES {(credit.total_amount || 0).toLocaleString()} · Paid KES{" "}
        {(credit.amount_paid || 0).toLocaleString()} · Balance KES{" "}
        <b>{(credit.balance || 0).toLocaleString()}</b>
      </div>
      {loading ? <p>Loading…</p> : rows.length === 0 ? (
        <p style={{ color: "#64748b" }}>No transactions yet.</p>
      ) : (
        <ul style={{ listStyle: "none", margin: 0, padding: 0, display: "grid", gap: 6 }}>
          {rows.map((r) => (
            <li key={r._id} style={historyRow}>
              <div>
                <b>KES {(r.amount || 0).toLocaleString()}</b>
                <span style={{ marginLeft: 8, fontSize: 11, color: "#475569" }}>
                  · {r.method || "—"}
                </span>
                {r.reference && (
                  <div style={{ fontSize: 11, color: "#64748b" }}>ref: {r.reference}</div>
                )}
              </div>
              <span style={{ fontSize: 11, color: "#94a3b8" }}>
                {(r.created_at || "").split("T")[0]}
              </span>
            </li>
          ))}
        </ul>
      )}
    </Modal>
  );
}

function Modal({ title, onClose, children }) {
  return (
    <div
      onClick={(e) => { if (e.target === e.currentTarget) onClose(); }}
      style={{
        position: "fixed", inset: 0, background: "rgba(15,23,42,0.55)",
        display: "flex", justifyContent: "center", alignItems: "center", zIndex: 1100, padding: 16,
      }}
    >
      <div style={{ background: "#fff", width: "min(520px, 100%)", maxHeight: "90vh", overflow: "auto", borderRadius: 14, padding: 18, boxShadow: "0 20px 50px rgba(0,0,0,0.25)" }}>
        <h3 style={{ margin: 0, marginBottom: 14 }}>{title}</h3>
        {children}
      </div>
    </div>
  );
}

function Field({ label, children }) {
  return (
    <label style={{ display: "block", marginBottom: 10 }}>
      <div style={{ fontSize: 12, fontWeight: 600, color: "#334155", marginBottom: 4 }}>{label}</div>
      {children}
    </label>
  );
}

const headerRow = {
  display: "flex", alignItems: "center", justifyContent: "space-between",
  gap: 12, flexWrap: "wrap", marginBottom: 16,
};
const summaryStrip = {
  background: "#f8fafc", padding: "10px 14px", borderRadius: 8, marginBottom: 14,
  fontSize: 14, color: "#0f172a", fontWeight: 600,
};
const cardRow = {
  background: "#fff", border: "1px solid #e2e8f0", borderRadius: 10,
  padding: "12px 14px", display: "flex", gap: 12, alignItems: "center",
  justifyContent: "space-between", flexWrap: "wrap",
};
const balanceCell = (bal) => ({
  fontWeight: 800, color: (bal || 0) > 0 ? "#b91c1c" : "#15803d",
  minWidth: 100, textAlign: "right",
});
const tag = (bg, color) => ({
  background: bg, color, fontSize: 11, fontWeight: 700,
  padding: "2px 8px", borderRadius: 999,
});
const btn = (color, disabled) => ({
  padding: "8px 12px", background: disabled ? "#cbd5e1" : color,
  color: "#fff", border: "none", borderRadius: 6, fontWeight: 700,
  fontSize: 13, cursor: disabled ? "not-allowed" : "pointer",
});
const selectInput = {
  padding: "6px 8px", borderRadius: 6, border: "1px solid #cbd5e1", background: "#fff", fontSize: 13,
};
const textInput = {
  width: "100%", padding: "8px 10px", borderRadius: 6,
  border: "1px solid #cbd5e1", fontSize: 14, outline: "none", boxSizing: "border-box",
};
const historyRow = {
  display: "flex", justifyContent: "space-between", alignItems: "center",
  padding: "8px 10px", border: "1px solid #e2e8f0", borderRadius: 6, fontSize: 13,
};
