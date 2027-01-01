import React, { useEffect, useState } from "react";

const getTodayIso = () => {
  const today = new Date();
  const y = today.getFullYear();
  const m = String(today.getMonth() + 1).padStart(2, "0");
  const d = String(today.getDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
};

const formatRupees = (value) =>
  `₹${Number(value || 0).toLocaleString("en-IN")}`;

const formatDueDate = (dateStr) => {
  if (!dateStr) return "—";
  const parsed = new Date(`${dateStr}T00:00:00`);
  if (Number.isNaN(parsed.getTime())) return dateStr;
  return parsed.toLocaleDateString("en-IN", {
    day: "numeric",
    month: "short",
    year: "numeric",
  });
};

const STATUS_BADGE_CLASSES = {
  active: "bg-teal-50 text-teal-800 border-teal-200",
  paused: "bg-[#eaeae5] text-[#73737c] border-[#d8d8d2]",
  ended: "bg-[#eaeae5] text-[#73737c] border-[#d8d8d2]",
};

export default function RecurringPage({ apiBase, refreshDashboard }) {
  const [items, setItems] = useState([]);
  const [totals, setTotals] = useState({
    count: 0,
    total_monthly_equivalent: 0,
    total_yearly_cost: 0,
    total_remaining_this_year_cost: 0,
    includes_variable_estimate: false,
  });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [actionBusyId, setActionBusyId] = useState(null);

  const [description, setDescription] = useState("");
  const [amount, setAmount] = useState("");
  const [type, setType] = useState("expense");
  const [category, setCategory] = useState("");
  const [frequency, setFrequency] = useState("monthly");
  const [startDate, setStartDate] = useState(getTodayIso);
  const [submitting, setSubmitting] = useState(false);
  const [formError, setFormError] = useState("");

  const fetchRecurring = async () => {
    setLoading(true);
    setError("");
    try {
      const res = await fetch(`${apiBase}/recurring`);
      if (!res.ok) {
        throw new Error(`Could not load recurring payments (status ${res.status})`);
      }
      const data = await res.json();
      setItems(Array.isArray(data?.items) ? data.items : []);
      setTotals(
        data?.totals || {
          count: 0,
          total_monthly_equivalent: 0,
          total_yearly_cost: 0,
          total_remaining_this_year_cost: 0,
          includes_variable_estimate: false,
        }
      );
    } catch (err) {
      setError(err?.message || "Failed to load recurring payments.");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    fetchRecurring();
  }, []);

  const handleCreate = async (e) => {
    e.preventDefault();
    setFormError("");

    const trimmedDesc = description.trim();
    if (!trimmedDesc) {
      setFormError("Please enter a description.");
      return;
    }

    const numericAmount = Number(amount);
    if (!Number.isFinite(numericAmount) || numericAmount <= 0) {
      setFormError("Amount must be greater than zero.");
      return;
    }

    setSubmitting(true);
    try {
      const res = await fetch(`${apiBase}/recurring`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          description: trimmedDesc,
          amount: numericAmount,
          type,
          category: category.trim() || null,
          frequency,
          start_date: startDate || null,
        }),
      });

      if (!res.ok) {
        let detail = "";
        try {
          const body = await res.json();
          if (typeof body?.detail === "string") {
            detail = body.detail;
          } else if (Array.isArray(body?.detail)) {
            detail = body.detail.map((d) => d?.msg).filter(Boolean).join("; ");
          }
        } catch {
          // ignore JSON parse error
        }

        if (res.status === 409) {
          setFormError(
            detail || "A recurring payment rule with this description, frequency, and type already exists."
          );
        } else if (res.status === 400 || res.status === 422) {
          setFormError(detail || "Invalid recurring payment details.");
        } else {
          setFormError(detail || `Could not create recurring rule (status ${res.status}).`);
        }
        return;
      }

      setDescription("");
      setAmount("");
      setCategory("");
      setType("expense");
      setFrequency("monthly");
      setStartDate(getTodayIso());

      await fetchRecurring();
      if (refreshDashboard) {
        await refreshDashboard();
      }
    } catch (err) {
      setFormError(err?.message || "Network error while creating recurring rule.");
    } finally {
      setSubmitting(false);
    }
  };

  const handleRowAction = async (rule, action) => {
    if (action === "end") {
      const ok = window.confirm(
        `End "${rule.description}"? It will stop posting future payments.`
      );
      if (!ok) return;
    } else if (action === "delete") {
      const ok = window.confirm(
        `Delete "${rule.description}"? Already-posted transactions are kept.`
      );
      if (!ok) return;
    }

    setActionBusyId(rule.id);
    setError("");
    try {
      const isDelete = action === "delete";
      const url = isDelete
        ? `${apiBase}/recurring/${rule.id}`
        : `${apiBase}/recurring/${rule.id}/${action}`;
      const res = await fetch(url, { method: isDelete ? "DELETE" : "POST" });
      if (!res.ok) {
        let detail = "";
        try {
          const body = await res.json();
          if (typeof body?.detail === "string") detail = body.detail;
        } catch {
          // ignore
        }
        throw new Error(detail || `Action failed (status ${res.status})`);
      }
      await fetchRecurring();
      if (refreshDashboard) {
        await refreshDashboard();
      }
    } catch (err) {
      setError(err?.message || "Could not update recurring rule.");
    } finally {
      setActionBusyId(null);
    }
  };

  return (
    <section className="flex-1 overflow-y-auto px-4 md:px-6 py-6">
      <div className="max-w-4xl mx-auto space-y-6">
        <div>
          <h2 className="text-lg font-semibold text-[#1a1a1e]">Recurring Payments</h2>
          <p className="text-xs text-[#73737c] mt-1">
            Manage automatic subscriptions, bills, and regular income.
          </p>
        </div>

        {/* Summary Tiles */}
        <div className="space-y-1.5">
          <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
            <div className="bg-[#f4f4f2] border border-[#e5e5e0] rounded px-4 py-3">
              <p className="text-[11px] uppercase tracking-wider text-[#73737c]">
                Monthly Total
              </p>
              <p className="text-base font-semibold text-[#1a1a1e] font-mono mt-1">
                {formatRupees(totals.total_monthly_equivalent)}
              </p>
            </div>
            <div className="bg-[#f4f4f2] border border-[#e5e5e0] rounded px-4 py-3">
              <p className="text-[11px] uppercase tracking-wider text-[#73737c]">
                Yearly Total
              </p>
              <p className="text-base font-semibold text-[#1a1a1e] font-mono mt-1">
                {formatRupees(totals.total_yearly_cost)}
              </p>
            </div>
            <div className="bg-[#f4f4f2] border border-[#e5e5e0] rounded px-4 py-3">
              <p className="text-[11px] uppercase tracking-wider text-[#73737c]">
                Still to Pay This Year
              </p>
              <p className="text-base font-semibold text-teal-800 font-mono mt-1">
                {formatRupees(totals.total_remaining_this_year_cost)}
              </p>
            </div>
          </div>
          {totals.includes_variable_estimate && (
            <p className="text-[11px] text-[#73737c]">
              includes estimates for variable bills
            </p>
          )}
        </div>

        {/* Add Form */}
        <form
          onSubmit={handleCreate}
          className="bg-[#f4f4f2] border border-[#e5e5e0] rounded p-4 space-y-3"
        >
          <h3 className="text-xs font-semibold uppercase tracking-wider text-[#1a1a1e]">
            Add Recurring Payment
          </h3>

          <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-3 gap-3">
            <div>
              <label className="block text-[11px] text-[#73737c] mb-1">
                Description
              </label>
              <input
                type="text"
                value={description}
                onChange={(e) => setDescription(e.target.value)}
                placeholder="e.g. Netflix"
                className="w-full px-2.5 py-1.5 text-xs bg-white border border-[#e5e5e0] rounded text-[#1a1a1e] focus:outline-none focus:border-teal-700"
                required
              />
            </div>

            <div>
              <label className="block text-[11px] text-[#73737c] mb-1">
                Amount (₹)
              </label>
              <input
                type="number"
                step="0.01"
                min="0.01"
                value={amount}
                onChange={(e) => setAmount(e.target.value)}
                placeholder="e.g. 999"
                className="w-full px-2.5 py-1.5 text-xs bg-white border border-[#e5e5e0] rounded text-[#1a1a1e] focus:outline-none focus:border-teal-700"
                required
              />
            </div>

            <div>
              <label className="block text-[11px] text-[#73737c] mb-1">
                Type
              </label>
              <select
                value={type}
                onChange={(e) => setType(e.target.value)}
                className="w-full px-2.5 py-1.5 text-xs bg-white border border-[#e5e5e0] rounded text-[#1a1a1e] focus:outline-none focus:border-teal-700"
              >
                <option value="expense">Expense</option>
                <option value="income">Income</option>
              </select>
            </div>

            <div>
              <label className="block text-[11px] text-[#73737c] mb-1">
                Category
              </label>
              <input
                type="text"
                value={category}
                onChange={(e) => setCategory(e.target.value)}
                placeholder="e.g. Entertainment"
                className="w-full px-2.5 py-1.5 text-xs bg-white border border-[#e5e5e0] rounded text-[#1a1a1e] focus:outline-none focus:border-teal-700"
              />
            </div>

            <div>
              <label className="block text-[11px] text-[#73737c] mb-1">
                Frequency
              </label>
              <select
                value={frequency}
                onChange={(e) => setFrequency(e.target.value)}
                className="w-full px-2.5 py-1.5 text-xs bg-white border border-[#e5e5e0] rounded text-[#1a1a1e] focus:outline-none focus:border-teal-700"
              >
                <option value="weekly">Weekly</option>
                <option value="monthly">Monthly</option>
                <option value="yearly">Yearly</option>
              </select>
            </div>

            <div>
              <label className="block text-[11px] text-[#73737c] mb-1">
                Start Date
              </label>
              <input
                type="date"
                value={startDate}
                onChange={(e) => setStartDate(e.target.value)}
                className="w-full px-2.5 py-1.5 text-xs bg-white border border-[#e5e5e0] rounded text-[#1a1a1e] focus:outline-none focus:border-teal-700"
              />
            </div>
          </div>

          {formError && (
            <p className="text-xs text-red-700 bg-red-50 border border-red-200 rounded px-3 py-2">
              {formError}
            </p>
          )}

          <div className="flex justify-end">
            <button
              type="submit"
              disabled={submitting}
              className="px-3.5 py-1.5 text-xs font-medium rounded bg-teal-700 text-white hover:bg-teal-800 disabled:opacity-50 disabled:cursor-not-allowed transition"
            >
              {submitting ? "Adding..." : "Add Recurring"}
            </button>
          </div>
        </form>

        {/* Error / Loading / Empty / List */}
        {error && (
          <div className="bg-red-50 border border-red-200 rounded px-4 py-3 text-xs text-red-700 flex items-center justify-between gap-3">
            <span>{error}</span>
            <button
              type="button"
              onClick={fetchRecurring}
              className="underline font-medium shrink-0"
            >
              Retry
            </button>
          </div>
        )}

        {loading ? (
          <div className="bg-[#f4f4f2] border border-[#e5e5e0] rounded p-8 text-center text-xs text-[#73737c]">
            Loading recurring payments...
          </div>
        ) : items.length === 0 ? (
          <div className="bg-[#f4f4f2] border border-[#e5e5e0] rounded p-8 text-center space-y-2">
            <p className="text-sm font-medium text-[#1a1a1e]">
              No recurring payments yet
            </p>
            <p className="text-xs text-[#73737c] max-w-md mx-auto">
              Add one using the form above, or add it via chat (for example:
              &ldquo;I pay 999 for Netflix every month&rdquo;).
            </p>
          </div>
        ) : (
          <div className="space-y-2.5">
            {items.map((rule) => {
              const isPaused = rule.status === "paused";
              const isEnded = rule.status === "ended";
              const isBusy = actionBusyId === rule.id;
              const badgeCls =
                STATUS_BADGE_CLASSES[rule.status] || STATUS_BADGE_CLASSES.paused;

              return (
                <div
                  key={rule.id}
                  className={`bg-[#f4f4f2] border border-[#e5e5e0] rounded px-4 py-3.5 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 ${
                    isPaused ? "opacity-60" : ""
                  }`}
                >
                  <div className="min-w-0 space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-sm font-medium text-[#1a1a1e] truncate">
                        {rule.description}
                      </span>
                      <span
                        className={`text-[10px] font-medium px-2 py-0.5 rounded-full border uppercase tracking-wide ${badgeCls}`}
                      >
                        {rule.status}
                      </span>
                      {rule.is_variable && (
                        <span className="text-[10px] font-medium px-2 py-0.5 rounded-full bg-amber-50 text-amber-800 border border-amber-200">
                          variable / estimate
                        </span>
                      )}
                    </div>

                    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-[#73737c]">
                      <span className="font-mono text-[#1a1a1e] font-medium">
                        {formatRupees(rule.amount_per_period)}
                      </span>
                      <span className="capitalize">{rule.frequency}</span>
                      <span className="capitalize">{rule.type}</span>
                      {rule.category && <span>{rule.category}</span>}
                      <span>Next due: {formatDueDate(rule.next_due_date)}</span>
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center gap-2 shrink-0">
                    {!isEnded && (
                      <button
                        type="button"
                        disabled={isBusy}
                        onClick={() =>
                          handleRowAction(rule, isPaused ? "resume" : "pause")
                        }
                        className="px-2.5 py-1 text-xs font-medium rounded border border-[#d8d8d2] bg-white text-[#1a1a1e] hover:bg-[#eaeae5] disabled:opacity-50"
                      >
                        {isPaused ? "Resume" : "Pause"}
                      </button>
                    )}
                    {!isEnded && (
                      <button
                        type="button"
                        disabled={isBusy}
                        onClick={() => handleRowAction(rule, "end")}
                        className="px-2.5 py-1 text-xs font-medium rounded border border-[#d8d8d2] bg-white text-[#1a1a1e] hover:bg-[#eaeae5] disabled:opacity-50"
                      >
                        End
                      </button>
                    )}
                    <button
                      type="button"
                      disabled={isBusy}
                      onClick={() => handleRowAction(rule, "delete")}
                      className="px-2.5 py-1 text-xs font-medium rounded border border-red-200 bg-white text-red-700 hover:bg-red-50 disabled:opacity-50"
                    >
                      Delete
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </section>
  );
}
