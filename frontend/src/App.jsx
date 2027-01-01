import React, { useState, useEffect, useRef } from 'react';
import ReactMarkdown from "react-markdown";
import RecurringPage from "./RecurringPage";

const API_BASE = "http://127.0.0.1:8000";

const getCurrentMonth = () => {
  const today = new Date();
  return `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, '0')}`;
};

const formatMonthLabel = (monthValue) => {
  if (!monthValue) return '';
  const date = new Date(`${monthValue}-01T00:00:00`);
  return Number.isNaN(date.getTime())
    ? monthValue
    : date.toLocaleString('en-IN', { month: 'long', year: 'numeric' });
};

const buildAvailableMonths = (transactions, selectedMonth) => {
  const months = new Set();
  const currentMonth = getCurrentMonth();
  if (currentMonth) months.add(currentMonth);
  if (selectedMonth) months.add(selectedMonth);

  for (const tx of transactions || []) {
    if (typeof tx?.date === 'string' && /^\d{4}-\d{2}/.test(tx.date)) {
      months.add(tx.date.slice(0, 7));
    }
  }

  return Array.from(months).sort((a, b) => b.localeCompare(a));
};

const promptMonthSwitchAfterImport = ({
  importedCount,
  previewRows,
  selectedMonth,
  onSwitchMonth,
}) => {
  if (!importedCount || !Array.isArray(previewRows) || previewRows.length === 0) {
    return false;
  }

  const importedMonths = Array.from(
    new Set(
      previewRows
        .map((row) => (typeof row?.date === 'string' ? row.date.slice(0, 7) : ''))
        .filter((month) => /^\d{4}-\d{2}$/.test(month))
    )
  ).sort((a, b) => b.localeCompare(a));

  if (importedMonths.length === 0 || !importedMonths.some((m) => m !== selectedMonth)) {
    return false;
  }

  const latestMonth = importedMonths[0];
  const latestLabel = formatMonthLabel(latestMonth);
  const otherMonthsCount = importedMonths.length - 1;
  const otherMonthsNote =
    otherMonthsCount > 0
      ? ` (and ${otherMonthsCount} other ${otherMonthsCount === 1 ? 'month' : 'months'})`
      : '';

  const confirmed = window.confirm(
    `Imported ${importedCount} transactions dated ${latestLabel}${otherMonthsNote}. Switch to ${latestLabel} now?`
  );

  if (confirmed && onSwitchMonth) {
    onSwitchMonth(latestMonth);
  }

  return true;
};

const CONVERSATION_STORAGE_KEY = "finwise_conversation_id";
const CHATS_COLLAPSED_STORAGE_KEY = "finwise_sidebar_chats_collapsed";

const generateConversationId = () =>
  globalThis.crypto?.randomUUID?.() ?? `finwise-${Date.now()}-${Math.random()}`;

const readStoredConversationId = () => {
  try {
    return window.localStorage.getItem(CONVERSATION_STORAGE_KEY);
  } catch {
    return null;
  }
};

const writeStoredConversationId = (id) => {
  try {
    if (id) {
      window.localStorage.setItem(CONVERSATION_STORAGE_KEY, id);
    } else {
      window.localStorage.removeItem(CONVERSATION_STORAGE_KEY);
    }
  } catch {
    // Ignore storage errors when localStorage is blocked
  }
};

const readChatsExpanded = () => {
  try {
    const raw = window.localStorage.getItem(CHATS_COLLAPSED_STORAGE_KEY);
    if (raw === null) return true;
    return raw !== "true";
  } catch {
    return true;
  }
};

const writeChatsExpanded = (expanded) => {
  try {
    window.localStorage.setItem(CHATS_COLLAPSED_STORAGE_KEY, String(!expanded));
  } catch {
    // Ignore storage errors when localStorage is blocked
  }
};

const formatMessageTime = (value) => {
  const date = value ? new Date(value) : new Date();
  if (Number.isNaN(date.getTime())) {
    return new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  }
  return date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
};

const groupConversationsByDate = (conversations) => {
  const groups = [
    { label: "Today", items: [] },
    { label: "Yesterday", items: [] },
    { label: "Previous 7 days", items: [] },
    { label: "Older", items: [] },
  ];

  const now = new Date();
  const todayStart = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const msPerDay = 24 * 60 * 60 * 1000;

  for (const conv of conversations) {
    const parsed = conv?.updated_at ? new Date(conv.updated_at) : null;
    if (!parsed || Number.isNaN(parsed.getTime())) {
      groups[3].items.push(conv);
      continue;
    }
    const itemDayStart = new Date(
      parsed.getFullYear(),
      parsed.getMonth(),
      parsed.getDate()
    ).getTime();
    const diffDays = Math.round((todayStart - itemDayStart) / msPerDay);

    if (diffDays <= 0) {
      groups[0].items.push(conv);
    } else if (diffDays === 1) {
      groups[1].items.push(conv);
    } else if (diffDays <= 7) {
      groups[2].items.push(conv);
    } else {
      groups[3].items.push(conv);
    }
  }

  return groups.filter((group) => group.items.length > 0);
};

const buildUiMessagesFromConversation = (detail) => {
  const serverMessages = detail?.messages || [];
  const mapped = serverMessages.map((msg) => ({
    sender: msg.role === "user" ? "user" : "assistant",
    text: msg.content,
    time: formatMessageTime(msg.created_at),
  }));

  const lastAssistantMsg = [...serverMessages]
    .reverse()
    .find((m) => m.role === "assistant");
  if (lastAssistantMsg?.pending_workflow && detail?.pending_workflow === null) {
    mapped.push({
      sender: "assistant",
      text: "That question is no longer waiting for an answer. Please send your request again.",
      time: formatMessageTime(new Date().toISOString()),
    });
  }
  return mapped;
};

const DIRECT_ERROR_STATUSES = new Set([400, 404, 409, 422]);

const getResponseErrorMessage = async (res, fallbackMessage = 'Request failed') => {
  if (DIRECT_ERROR_STATUSES.has(res.status)) {
    try {
      const data = await res.json();
      if (typeof data?.detail === 'string' && data.detail) {
        return data.detail;
      }
      if (Array.isArray(data?.detail)) {
        const messages = data.detail.map((item) => item?.msg).filter(Boolean);
        if (messages.length > 0) {
          return messages.join('; ');
        }
      }
    } catch {
      // ignore JSON parse failure
    }
  }
  return `${fallbackMessage} (status ${res.status})`;
};

const IconOverview = () => (
  <svg className="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="1.75" d="M4 6a2 2 0 012-2h2a2 2 0 012 2v2a2 2 0 01-2 2H6a2 2 0 01-2-2V6zM14 6a2 2 0 012-2h2a2 2 0 012 2v2a2 2 0 01-2 2h-2a2 2 0 01-2-2V6zM4 16a2 2 0 012-2h2a2 2 0 012 2v2a2 2 0 01-2 2H6a2 2 0 01-2-2v-2zM14 16a2 2 0 012-2h2a2 2 0 012 2v2a2 2 0 01-2 2h-2a2 2 0 01-2-2v-2z" />
  </svg>
);

const IconTransactions = () => (
  <svg className="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="1.75" d="M8 7h12m0 0l-4-4m4 4l-4 4m0 6H4m0 0l4 4m-4-4l4-4" />
  </svg>
);

const IconBudgets = () => (
  <svg className="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="1.75" d="M11 3.055A9.001 9.001 0 1020.945 13H11V3.055z" />
    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="1.75" d="M20.488 9H15V3.512A9.025 9.025 0 0120.488 9z" />
  </svg>
);

const IconGoals = () => (
  <svg className="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="1.75" d="M9 12l2 2 4-4m6 2a9 9 0 11-18 0 9 9 0 0118 0z" />
  </svg>
);

const IconQuickAnalysis = () => (
  <svg className="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="1.75" d="M4 19V5m0 14h16M8 15l3-3 3 2 5-6" />
  </svg>
);

const IconRecurring = () => (
  <svg className="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="1.75" d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
  </svg>
);

const IconSend = () => (
  <svg className="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M5 10l7-7m0 0l7 7m-7-7v18" />
  </svg>
);

const IconMenu = () => (
  <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="1.75" d="M4 6h16M4 12h16M4 18h16" />
  </svg>
);

const IconClose = () => (
  <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="1.75" d="M6 18L18 6M6 6l12 12" />
  </svg>
);

const IconSparkles = () => (
  <svg className="w-3.5 h-3.5 text-teal-700" fill="none" stroke="currentColor" viewBox="0 0 24 24">
    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="1.75" d="M13 10V3L4 14h7v7l9-11h-7z" />
  </svg>
);

const IconChevronDown = ({ className = "w-3.5 h-3.5" }) => (
  <svg className={className} fill="none" stroke="currentColor" viewBox="0 0 24 24">
    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="1.75" d="M19 9l-7 7-7-7" />
  </svg>
);

const IconPlus = () => (
  <svg className="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M12 4v16m8-8H4" />
  </svg>
);

const IconTrash = () => (
  <svg
    xmlns="http://www.w3.org/2000/svg"
    viewBox="0 0 16 16"
    fill="currentColor"
    className="w-3.5 h-3.5"
  >
    <path
      fillRule="evenodd"
      d="M5 3.25V4H2.75a.75.75 0 0 0 0 1.5h.3l.815 8.15A1.5 1.5 0 0 0 5.357 15h5.285a1.5 1.5 0 0 0 1.493-1.35l.815-8.15h.3a.75.75 0 0 0 0-1.5H11v-.75A2.25 2.25 0 0 0 8.75 1h-1.5A2.25 2.25 0 0 0 5 3.25Zm2.25-.75a.75.75 0 0 0-.75.75V4h3v-.75a.75.75 0 0 0-.75-.75h-1.5ZM6.05 6a.75.75 0 0 1 .787.713l.275 5.5a.75.75 0 0 1-1.498.075l-.275-5.5A.75.75 0 0 1 6.05 6Zm3.9 0a.75.75 0 0 1 .712.787l-.275 5.5a.75.75 0 0 1-1.498-.075l.275-5.5a.75.75 0 0 1 .786-.711Z"
      clipRule="evenodd"
    />
  </svg>
);

const Sidebar = ({
  activeTab,
  setActiveTab,
  mobileOpen,
  setMobileOpen,
  onReset,
  conversations,
  activeConversationId,
  conversationsLoading,
  onSelectConversation,
  onNewChat,
  onDeleteConversation,
}) => {
  const [chatsExpanded, setChatsExpanded] = useState(readChatsExpanded);

  const toggleChatsExpanded = () => {
    setChatsExpanded((prev) => {
      const next = !prev;
      writeChatsExpanded(next);
      return next;
    });
  };

  const groupedConversations = groupConversationsByDate(conversations);

  const navItems = [
    { id: 'overview', label: 'Overview', icon: IconOverview },
    { id: 'transactions', label: 'Transactions', icon: IconTransactions },
    { id: 'budgets', label: 'Budgets', icon: IconBudgets },
    { id: 'goals', label: 'Goals', icon: IconGoals },
    { id: 'recurring', label: 'Recurring', icon: IconRecurring },
    { id: 'quick-analysis', label: 'Quick Analysis', icon: IconQuickAnalysis },
  ];

  const content = (
    <div className="flex flex-col h-full bg-[#f4f4f2] border-r border-[#e5e5e0] w-56 select-none">
      {/* App Branding Header */}
      <div className="shrink-0 p-4 border-b border-[#e5e5e0]/70 flex items-center justify-between">
        <div className="flex items-center gap-2.5">
          <div className="w-2 h-2 rounded-full bg-teal-700"></div>
          <div>
            <h1 className="font-semibold text-[#1a1a1e] text-xs tracking-tight leading-none">Finwise</h1>
            <p className="text-[10px] text-[#73737c] mt-0.5 tracking-wide font-normal">Personal Finance</p>
          </div>
        </div>
        {mobileOpen && (
          <button onClick={() => setMobileOpen(false)} className="md:hidden text-[#73737c] hover:text-[#1a1a1e]">
            <IconClose />
          </button>
        )}
      </div>

      {/* Navigation Items */}
      <nav className="shrink-0 py-3 px-2 space-y-0.5">
        {navItems.map((item) => {
          const Icon = item.icon;
          const isActive = activeTab === item.id;
          return (
            <button
              key={item.id}
              onClick={() => {
                setActiveTab(item.id);
                setMobileOpen(false);
              }}
              className={`w-full flex items-center gap-2.5 px-2.5 py-1.5 rounded text-xs font-medium transition-all ${
                isActive
                  ? 'bg-[#e8e8e3] text-[#1a1a1e]'
                  : 'text-[#73737c] hover:text-[#1a1a1e] hover:bg-[#eaeae5]/60'
              }`}
            >
              <Icon />
              <span>{item.label}</span>
            </button>
          );
        })}
      </nav>

      {/* Chats Section */}
      <div className="flex-1 min-h-0 flex flex-col px-2 pb-2 border-t border-[#e5e5e0]/70 pt-2.5">
        <div className="shrink-0 flex items-center justify-between px-1.5 mb-1.5">
          <button
            type="button"
            onClick={toggleChatsExpanded}
            aria-expanded={chatsExpanded}
            className="flex items-center gap-1 text-[11px] font-semibold uppercase tracking-wider text-[#73737c] hover:text-[#1a1a1e] transition"
          >
            <IconChevronDown
              className={`w-3 h-3 transition-transform ${chatsExpanded ? '' : '-rotate-90'}`}
            />
            <span>Chats</span>
          </button>
          <button
            type="button"
            onClick={onNewChat}
            aria-label="New chat"
            title="New chat"
            className="p-1 rounded text-[#73737c] hover:text-[#1a1a1e] hover:bg-[#e8e8e3] transition"
          >
            <IconPlus />
          </button>
        </div>

        {chatsExpanded && (
          <div className="flex-1 min-h-0 max-h-72 overflow-y-auto space-y-2.5 pr-0.5">
            {conversationsLoading && conversations.length === 0 ? (
              <div className="px-2 py-1.5 text-[11px] text-[#73737c]">
                Loading chats...
              </div>
            ) : conversations.length === 0 ? (
              <div className="px-2 py-1.5 text-[11px] text-[#73737c]">
                No chats yet
              </div>
            ) : (
              groupedConversations.map((group) => (
                <div key={group.label}>
                  <div className="px-2 pb-1 text-[10px] font-medium uppercase tracking-wider text-[#8c8c94]">
                    {group.label}
                  </div>
                  <div className="space-y-0.5">
                    {group.items.map((conv) => {
                      const isActive = conv.id === activeConversationId;
                      return (
                        <div
                          key={conv.id}
                          onClick={() => onSelectConversation(conv.id)}
                          className={`group flex items-center gap-1.5 px-2 py-1.5 rounded text-xs cursor-pointer transition ${
                            isActive
                              ? 'bg-[#e8e8e3] text-[#1a1a1e] font-medium'
                              : 'text-[#52525b] hover:text-[#1a1a1e] hover:bg-[#eaeae5]/60'
                          }`}
                        >
                          <span className="truncate flex-1 min-w-0">
                            {conv.title || 'Untitled conversation'}
                          </span>
                          <button
                            type="button"
                            aria-label="Delete conversation"
                            title="Delete conversation"
                            onClick={(e) => onDeleteConversation(e, conv.id)}
                            className="shrink-0 p-0.5 rounded text-[#73737c] opacity-35 group-hover:opacity-75 hover:!opacity-100 hover:text-red-600 transition-opacity"
                          >
                            <IconTrash />
                          </button>
                        </div>
                      );
                    })}
                  </div>
                </div>
              ))
            )}
          </div>
        )}
      </div>

      {/* User / Workspace Footer */}
      <div className="shrink-0 p-3 border-t border-[#e5e5e0]">

  <button
    type="button"
    onClick={onReset}
    className="w-full mb-3 px-3 py-2 text-xs font-medium rounded-lg border border-red-200 text-red-600 hover:bg-red-50 transition"
  >
    Reset Everything
  </button>

  <div className="flex items-center gap-2.5 px-2 py-1.5 rounded bg-[#ebebe6] border border-[#deded8]/80">
    <div className="w-6 h-6 rounded bg-[#1a1a1e] text-[#f9f9f8] flex items-center justify-center text-[10px] font-semibold">
      J
    </div>

    <div className="flex-1 min-w-0">
      <p className="text-[10px] text-[#73737c] truncate leading-tight">
        Personal Workspace
      </p>
    </div>
  </div>

</div>
    </div>
  );

  return (
    <>
      <aside className="hidden md:block h-screen sticky top-0 shrink-0">
        {content}
      </aside>

      {mobileOpen && (
        <div className="fixed inset-0 z-50 md:hidden flex">
          <div className="fixed inset-0 bg-black/15 backdrop-blur-xs" onClick={() => setMobileOpen(false)} />
          <div className="relative z-10 h-full">{content}</div>
        </div>
      )}
    </>
  );
};

const Header = ({ onMobileMenuClick, selectedMonth, onMonthChange, availableMonths }) => {
  const monthOptions = availableMonths.map((value) => ({
    value,
    label: formatMonthLabel(value),
  }));

  return (
    <header className="border-b border-[#e5e5e0] bg-[#f9f9f8] px-6 py-3.5 flex items-center justify-between sticky top-0 z-10">
      <div className="flex items-center gap-2.5">
        <button
          onClick={onMobileMenuClick}
          className="md:hidden p-1 text-[#73737c] hover:text-[#1a1a1e] hover:bg-[#e8e8e3] rounded"
        >
          <IconMenu />
        </button>
        <div>
          <h2 className="text-sm font-semibold text-[#1a1a1e] tracking-tight leading-snug">Good afternoon</h2>
          <p className="text-[11px] text-[#73737c]">Here's your financial overview.</p>
        </div>
      </div>

      <div className="flex items-center gap-3">
        <select
          value={selectedMonth}
          onChange={(event) => onMonthChange(event.target.value)}
          aria-label="Select overview month"
          className="bg-[#f4f4f2] border border-[#e5e5e0] text-[#1a1a1e] text-xs font-medium rounded px-2.5 py-1 focus:outline-none cursor-pointer"
        >
          {monthOptions.map((month) => (
            <option key={month.value} value={month.value}>{month.label}</option>
          ))}
        </select>

        <div className="w-6 h-6 rounded-full bg-[#1a1a1e] text-[#f9f9f8] flex items-center justify-center text-[10px] font-semibold">
          J
        </div>
      </div>
    </header>
  );
};

const FinancialSummary = ({ metrics }) => {
  return (
    <section className="bg-[#f9f9f8] border-b border-[#e5e5e0] px-6 py-3">
      <div className="max-w-3xl mx-auto grid grid-cols-2 sm:grid-cols-4 gap-3">
        <div className="p-2.5 bg-[#f4f4f2]/70 border border-[#e5e5e0] rounded">
          <p className="text-[10px] font-medium uppercase tracking-wider text-[#73737c]">Available Balance</p>
          <p className="text-base font-semibold text-[#1a1a1e] mt-0.5 tracking-tight font-mono">₹{metrics.balance.toLocaleString()}</p>
        </div>

        <div className="p-2.5 bg-[#f4f4f2]/70 border border-[#e5e5e0] rounded">
          <p className="text-[10px] font-medium uppercase tracking-wider text-[#73737c]">Income</p>
          <p className="text-sm font-medium text-teal-800 mt-0.5 tracking-tight font-mono">₹{metrics.income.toLocaleString()}</p>
        </div>

        <div className="p-2.5 bg-[#f4f4f2]/70 border border-[#e5e5e0] rounded">
          <p className="text-[10px] font-medium uppercase tracking-wider text-[#73737c]">Expenses</p>
          <p className="text-sm font-medium text-[#1a1a1e] mt-0.5 tracking-tight font-mono">₹{metrics.expenses.toLocaleString()}</p>
        </div>

        <div className="p-2.5 bg-[#f4f4f2]/70 border border-[#e5e5e0] rounded">
          <p className="text-[10px] font-medium uppercase tracking-wider text-[#73737c]">Savings</p>
          <p className="text-sm font-medium text-[#1a1a1e] mt-0.5 tracking-tight font-mono">₹{metrics.savings.toLocaleString()}</p>
        </div>
      </div>
    </section>
  );
};

const FormattedFinancialTable = ({ breakdown }) => {
  if (!breakdown) return null;

  return (
    <div className="mt-2.5 border border-[#e5e5e0] rounded bg-[#f4f4f2]/60 overflow-hidden text-xs max-w-sm">
      <div className="grid grid-cols-2 bg-[#eaeae5]/70 px-3 py-1.5 font-medium text-[#73737c] border-b border-[#e5e5e0] text-[11px]">
        <span>Category</span>
        <span className="text-right">Amount</span>
      </div>
      <div className="grid grid-cols-2 px-3 py-1 border-b border-[#e5e5e0]/50 text-[#1a1a1e]">
        <span className="text-[#73737c]">Income</span>
        <span className="text-right font-mono">₹{breakdown.income?.toLocaleString() || '60,000'}</span>
      </div>
      <div className="grid grid-cols-2 px-3 py-1 border-b border-[#e5e5e0]/50 text-[#1a1a1e]">
        <span className="text-[#73737c]">Expenses</span>
        <span className="text-right font-mono">₹{breakdown.expenses?.toLocaleString() || '8,649'}</span>
      </div>
      <div className="grid grid-cols-2 px-3 py-1 border-b border-[#e5e5e0]/50 text-[#1a1a1e]">
        <span className="text-[#73737c]">Savings</span>
        <span className="text-right font-mono">₹{breakdown.savings?.toLocaleString() || '5,000'}</span>
      </div>
      <div className="grid grid-cols-2 px-3 py-1.5 font-semibold text-[#1a1a1e] bg-[#f9f9f8]">
        <span>Remaining</span>
        <span className="text-right font-mono text-teal-800">₹{breakdown.remaining?.toLocaleString() || '46,351'}</span>
      </div>
    </div>
  );
};

const PromptSuggestions = ({ onSelect }) => {
  const prompts = [
    'Analyze spending',
    'Review budget',
    'Check purchase',
    'Add expense',
  ];

  return (
    <div className="flex flex-wrap gap-1.5 justify-center mt-5">
      {prompts.map((prompt, idx) => (
        <button
          key={idx}
          onClick={() => onSelect(prompt)}
          className="text-xs bg-[#f4f4f2] hover:bg-[#eaeae5] border border-[#e5e5e0] text-[#1a1a1e] px-3 py-1 rounded transition-colors"
        >
          {prompt}
        </button>
      ))}
    </div>
  );
};

const MessageItem = ({ msg }) => {
  const isUser = msg.sender === "user";

  return (
    <div
      className={`flex flex-col mb-3.5 ${
        isUser ? "items-end" : "items-start"
      }`}
    >
      <div
        className={`max-w-[85%] md:max-w-[75%] px-3.5 py-2.5 rounded text-xs md:text-sm leading-relaxed ${
          isUser
            ? "bg-[#1a1a1e] text-[#f9f9f8]"
            : "bg-[#f4f4f2] border border-[#e5e5e0] text-[#1a1a1e]"
        }`}
      >
        {isUser ? (
          <p className="whitespace-pre-wrap">{msg.text}</p>
        ) : (
          <ReactMarkdown
            components={{
              p: ({ children }) => (
                <p className="mb-2 last:mb-0">{children}</p>
              ),

              strong: ({ children }) => (
                <strong className="font-semibold text-[#1a1a1e]">
                  {children}
                </strong>
              ),

              ul: ({ children }) => (
                <ul className="list-disc pl-5 space-y-1 mb-2">
                  {children}
                </ul>
              ),

              ol: ({ children }) => (
                <ol className="list-decimal pl-5 space-y-1 mb-2">
                  {children}
                </ol>
              ),

              li: ({ children }) => (
                <li className="leading-relaxed">
                  {children}
                </li>
              ),

              h1: ({ children }) => (
                <h1 className="text-base font-semibold mb-2">
                  {children}
                </h1>
              ),

              h2: ({ children }) => (
                <h2 className="text-sm font-semibold mb-2">
                  {children}
                </h2>
              ),

              h3: ({ children }) => (
                <h3 className="text-sm font-semibold mb-1">
                  {children}
                </h3>
              ),
            }}
          >
            {msg.text}
          </ReactMarkdown>
        )}

        {msg.breakdown && (
          <FormattedFinancialTable breakdown={msg.breakdown} />
        )}
      </div>

      <span className="text-[10px] text-[#73737c] mt-1 px-0.5">
        {msg.time}
      </span>
    </div>
  );
};

const ChatInput = ({ onSend, loading }) => {
  const [text, setText] = useState('');

  const handleKeyDown = (e) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      handleSubmit();
    }
  };

  const handleSubmit = () => {
    if (!text.trim() || loading) return;
    onSend(text);
    setText('');
  };

  return (
    <div className="p-4 bg-[#f9f9f8] border-t border-[#e5e5e0]">
      <div className="max-w-3xl mx-auto">
        <div className="relative flex items-center bg-[#f4f4f2] border border-[#e5e5e0] rounded focus-within:border-[#1a1a1e] transition-colors">
          <textarea
            rows={1}
            value={text}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={handleKeyDown}
            placeholder="Ask about your finances..."
            className="w-full bg-transparent px-3.5 py-2.5 text-xs md:text-sm text-[#1a1a1e] placeholder-[#73737c] resize-none focus:outline-none max-h-20"
          />
          <button
            onClick={handleSubmit}
            disabled={!text.trim() || loading}
            className={`mr-2 p-1.5 rounded transition-colors ${
              text.trim() && !loading
                ? 'bg-[#1a1a1e] text-[#f9f9f8] hover:bg-[#2e2e33]'
                : 'bg-[#e5e5e0] text-[#73737c] cursor-not-allowed'
            }`}
          >
            <IconSend />
          </button>
        </div>
        <div className="flex justify-between items-center text-[10px] text-[#73737c] mt-1.5 px-0.5">
          <span>Finwise Intelligence v1.2</span>
          <span>
            <kbd className="bg-[#e5e5e0] px-1 rounded text-[#1a1a1e]">↵</kbd> Send &nbsp;
            <kbd className="bg-[#e5e5e0] px-1 rounded text-[#1a1a1e]">Shift + ↵</kbd> New line
          </span>
        </div>
      </div>
    </div>
  );
};

const TransactionsPage = ({
  transactions,
  selectedMonth,
  refreshDashboard,
  onImportCSV,
}) => {
  const [editingTransaction, setEditingTransaction] = useState(null);
  const [showAllMonths, setShowAllMonths] = useState(false);

  const [form, setForm] = useState({
    description: "",
    amount: "",
    category: "",
    frequency: "one_time",
  });

  const handleEditClick = (transaction) => {
    setEditingTransaction(transaction);

    setForm({
      description: transaction.description || "",
      amount: transaction.amount || "",
      category: transaction.category || "",
      frequency: transaction.frequency || "one_time",
    });
  };

  const handleCloseModal = () => {
    setEditingTransaction(null);
  };

  const handleChange = (e) => {
    setForm({
      ...form,
      [e.target.name]: e.target.value,
    });
  };

  const handleUpdate = async (e) => {
    e.preventDefault();

    try {
      const res = await fetch(
        `http://127.0.0.1:8000/transactions/${editingTransaction.id}`,
        {
          method: "PUT",
          headers: {
            "Content-Type": "application/json",
          },
          body: JSON.stringify({
            description: form.description,
            amount: Number(form.amount),
            category: form.category,
            frequency: form.frequency,
          }),
        }
      );

      if (!res.ok) {
        throw new Error("Update failed");
      }

      await refreshDashboard();

      handleCloseModal();

    } catch (error) {
      console.error("Failed to update transaction:", error);
      alert("Could not update transaction.");
    }
  };

  const handleDelete = async (id) => {
    const confirmed = window.confirm(
      "Are you sure you want to delete this transaction?"
    );

    if (!confirmed) return;

    try {
      const res = await fetch(
        `http://127.0.0.1:8000/transactions/${id}`,
        {
          method: "DELETE",
        }
      );

      if (!res.ok) {
        throw new Error("Delete failed");
      }

      await refreshDashboard();

    } catch (error) {
      console.error("Failed to delete transaction:", error);
      alert("Could not delete transaction.");
    }
  };

  const visibleTransactions = showAllMonths
    ? transactions
    : transactions.filter(
        (transaction) =>
          typeof transaction.date === "string" &&
          transaction.date.startsWith(selectedMonth)
      );

  return (
    <>
      <section className="flex-1 overflow-y-auto px-6 py-6">
        <div className="max-w-4xl mx-auto">

          {/* Header */}
          <div className="flex items-center justify-between mb-6">
            <div>
  <h2 className="text-lg font-semibold text-[#1a1a1e]">
    Transactions
  </h2>

  <p className="text-xs text-[#73737c] mt-1">
    Your recent financial activity · {showAllMonths ? "All months" : formatMonthLabel(selectedMonth)}
  </p>
</div>
            <div className="flex items-center gap-3">
              <label className="flex items-center gap-2 text-xs text-[#73737c] cursor-pointer select-none">
                <input
                  type="checkbox"
                  checked={showAllMonths}
                  onChange={(e) => setShowAllMonths(e.target.checked)}
                  className="rounded border-[#deded9] text-[#1a1a1e] focus:ring-0 cursor-pointer"
                />
                Show all months
              </label>
              <button
                type="button"
                onClick={onImportCSV}
                className="px-3 py-2 text-sm font-medium rounded-lg bg-[#1a1a1e] text-white hover:opacity-90 transition"
              >
                Import CSV
              </button>
            </div>
          </div>

          {/* Transactions */}
          <div className="bg-[#f4f4f2] border border-[#e5e5e0] rounded overflow-hidden">

            {visibleTransactions.length === 0 ? (
              <div className="p-10 text-center text-sm text-[#73737c]">
                {showAllMonths ? "No transactions yet." : "No transactions for this month."}
              </div>
            ) : (
              visibleTransactions.map((transaction) => (
                <div
                  key={transaction.id}
                  className="flex items-center justify-between px-4 py-3 border-b border-[#e5e5e0] last:border-b-0"
                >

                  {/* Transaction info */}
                  <div>
                    <p className="text-sm font-medium text-[#1a1a1e]">
                      {transaction.description}
                    </p>

                    <p className="text-[11px] text-[#73737c] mt-0.5">
                      #{transaction.id} · {transaction.category} · {transaction.date}
                    </p>
                  </div>

                  {/* Amount + actions */}
                  <div className="flex items-center gap-4">

                    <div
                      className={`text-sm font-medium ${
                        transaction.type === "income"
                          ? "text-teal-700"
                          : transaction.type === "expense"
                          ? "text-[#1a1a1e]"
                          : "text-[#73737c]"
                      }`}
                    >
                      {transaction.type === "income" ? "+" : "-"}
                      ₹{Number(transaction.amount).toLocaleString()}
                    </div>

                    <button
                      onClick={() => handleEditClick(transaction)}
                      className="text-xs text-[#73737c] hover:text-[#1a1a1e]"
                    >
                      Edit
                    </button>

                    <button
                      onClick={() => handleDelete(transaction.id)}
                      className="text-xs text-red-600 hover:text-red-700"
                    >
                      Delete
                    </button>

                  </div>
                </div>
              ))
            )}

          </div>
        </div>
      </section>

      {/* Edit Modal */}
      {editingTransaction && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/30 px-4">

          <div className="w-full max-w-md bg-[#f9f9f8] rounded-xl shadow-xl border border-[#e5e5e0]">

            {/* Modal header */}
            <div className="flex items-center justify-between px-5 py-4 border-b border-[#e5e5e0]">

              <div>
                <h3 className="text-sm font-semibold text-[#1a1a1e]">
                  Edit Transaction
                </h3>

                <p className="text-[11px] text-[#73737c] mt-1">
                  Update the transaction details
                </p>
              </div>

              <button
                onClick={handleCloseModal}
                className="text-lg text-[#73737c] hover:text-[#1a1a1e]"
              >
                ×
              </button>

            </div>

            {/* Form */}
            <form
              onSubmit={handleUpdate}
              className="p-5 space-y-4"
            >

              {/* Description */}
              <div>
                <label className="block text-xs font-medium text-[#1a1a1e] mb-1.5">
                  Description
                </label>

                <input
                  type="text"
                  name="description"
                  value={form.description}
                  onChange={handleChange}
                  className="w-full px-3 py-2.5 text-sm bg-white border border-[#deded9] rounded-lg outline-none focus:border-[#1a1a1e]"
                  required
                />
              </div>

              {/* Amount */}
              <div>
                <label className="block text-xs font-medium text-[#1a1a1e] mb-1.5">
                  Amount
                </label>

                <input
                  type="number"
                  name="amount"
                  value={form.amount}
                  onChange={handleChange}
                  min="0"
                  step="0.01"
                  className="w-full px-3 py-2.5 text-sm bg-white border border-[#deded9] rounded-lg outline-none focus:border-[#1a1a1e]"
                  required
                />
              </div>

              {/* Category */}
              <div>
                <label className="block text-xs font-medium text-[#1a1a1e] mb-1.5">
                  Category
                </label>

                <select
                  name="category"
                  value={form.category}
                  onChange={handleChange}
                  className="w-full px-3 py-2.5 text-sm bg-white border border-[#deded9] rounded-lg outline-none focus:border-[#1a1a1e]"
                  required
                >
                  {editingTransaction.type === "expense" ? (
                    <>
                      <option value="Food">Food</option>
                      <option value="Transport">Transport</option>
                      <option value="Shopping">Shopping</option>
                      <option value="Entertainment">Entertainment</option>
                      <option value="Subscriptions">Subscriptions</option>
                      <option value="Bills & Utilities">Bills & Utilities</option>
                      <option value="Rent">Rent</option>
                      <option value="Education">Education</option>
                      <option value="Healthcare">Healthcare</option>
                      <option value="EMI">EMI</option>
                      <option value="Travel">Travel</option>
                      <option value="Groceries">Groceries</option>
                      <option value="Personal">Personal</option>
                      <option value="Other">Other</option>
                    </>
                  ) : (
                    <option value={form.category}>{form.category}</option>
                  )}
                </select>
              </div>

              {/* Frequency */}
              <div>
                <label className="block text-xs font-medium text-[#1a1a1e] mb-1.5">
                  Frequency
                </label>

                <select
                  name="frequency"
                  value={form.frequency}
                  onChange={handleChange}
                  className="w-full px-3 py-2.5 text-sm bg-white border border-[#deded9] rounded-lg outline-none focus:border-[#1a1a1e]"
                >
                  <option value="one_time">One time</option>
                  <option value="recurring">Recurring</option>
                  <option value="variable_recurring">
                    Variable recurring
                  </option>
                  <option value="emi">EMI</option>
                </select>
              </div>

              {/* Buttons */}
              <div className="flex justify-end gap-2 pt-3">

                <button
                  type="button"
                  onClick={handleCloseModal}
                  className="px-4 py-2 text-xs font-medium text-[#73737c] border border-[#deded9] rounded-lg hover:bg-[#eeeeeb]"
                >
                  Cancel
                </button>

                <button
                  type="submit"
                  className="px-4 py-2 text-xs font-medium text-white bg-[#1a1a1e] rounded-lg hover:bg-[#2e2e33]"
                >
                  Save Changes
                </button>

              </div>

            </form>

          </div>
        </div>
      )}
    </>
  );
};

const QuickAnalysisPage = ({ onImportComplete, selectedMonth, onSelectMonth }) => {
  const [file, setFile] = useState(null);
  const [preview, setPreview] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [amountDirection, setAmountDirection] = useState('auto');
  const [report, setReport] = useState(null);
  const [reportLoading, setReportLoading] = useState(false);
  const [insights, setInsights] = useState(null);
  const [insightsLoading, setInsightsLoading] = useState(false);
  const [question, setQuestion] = useState('');
  const [answer, setAnswer] = useState(null);
  const [questionLoading, setQuestionLoading] = useState(false);
  const [importLoading, setImportLoading] = useState(false);

  const previewStatement = async (direction = amountDirection) => {
    if (!file) return;

    setLoading(true);
    setError('');

    try {
      const formData = new FormData();
      formData.append('file', file);
      formData.append('amount_direction', direction);

      const res = await fetch('http://127.0.0.1:8000/quick-analysis/preview', {
        method: 'POST',
        body: formData,
      });

      if (!res.ok) {
        setError(await getResponseErrorMessage(res, 'Could not read this file. Please try a CSV bank statement.'));
        return;
      }

      const data = await res.json();

      setPreview(data);
      setReport(null);
      setInsights(null);
      setAnswer(null);
    } catch (requestError) {
      console.error('Quick Analysis preview failed:', requestError);
      setError('Could not read this file. Please try a CSV bank statement.');
    } finally {
      setLoading(false);
    }
  };

  const askStatementQuestion = async () => {
    if (!question.trim() || !report) return;

    setQuestionLoading(true);
    setError('');

    try {
      const res = await fetch('http://127.0.0.1:8000/quick-analysis/question', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ question, report }),
      });

      if (!res.ok) {
        setError(await getResponseErrorMessage(res, 'Could not answer that question for this statement.'));
        return;
      }

      const data = await res.json();

      setAnswer({ question, ...data });
      setQuestion('');
    } catch (requestError) {
      console.error('Quick Analysis question failed:', requestError);
      setError('Could not answer that question for this statement.');
    } finally {
      setQuestionLoading(false);
    }
  };

  const importStatementTransactions = async () => {
    if (!preview?.transactions?.length) return;

    const confirmed = window.confirm(
      `Import ${preview.transactions.length} new transaction(s) into your saved finances?`
    );

    if (!confirmed) return;

    setImportLoading(true);
    setError('');

    try {
      const res = await fetch('http://127.0.0.1:8000/quick-analysis/import', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ transactions: preview.transactions }),
      });

      if (!res.ok) {
        setError(await getResponseErrorMessage(res, 'Could not import these statement transactions.'));
        return;
      }

      const data = await res.json();

      await onImportComplete();
      const prompted = promptMonthSwitchAfterImport({
        importedCount: data.imported,
        previewRows: preview?.transactions,
        selectedMonth,
        onSwitchMonth: onSelectMonth,
      });
      if (!prompted) {
        const skippedNote = data.skipped_invalid_date > 0
          ? ` ${data.skipped_invalid_date} skipped due to invalid or future date.`
          : '';
        alert(`${data.imported} transaction(s) imported. ${data.duplicates} duplicate(s) skipped.${skippedNote}`);
      }
    } catch (requestError) {
      console.error('Quick Analysis import failed:', requestError);
      setError('Could not import these statement transactions.');
    } finally {
      setImportLoading(false);
    }
  };

  const generateReport = async () => {
    if (!preview) return;

    setReportLoading(true);
    setError('');

    try {
      const res = await fetch('http://127.0.0.1:8000/quick-analysis/report', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ transactions: preview.analysis_transactions }),
      });

      if (!res.ok) {
        setError(await getResponseErrorMessage(res, 'Could not generate an analysis report for this file.'));
        return;
      }

      const data = await res.json();

      setReport(data);
      setInsights(null);
    } catch (requestError) {
      console.error('Quick Analysis report failed:', requestError);
      setError('Could not generate an analysis report for this file.');
    } finally {
      setReportLoading(false);
    }
  };

  const generateInsights = async () => {
    if (!report) return;

    setInsightsLoading(true);
    setError('');

    try {
      const res = await fetch('http://127.0.0.1:8000/quick-analysis/insights', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ report }),
      });

      if (!res.ok) {
        setError(await getResponseErrorMessage(res, 'Could not generate insights for this statement.'));
        return;
      }

      const data = await res.json();

      setInsights(data);
    } catch (requestError) {
      console.error('Quick Analysis insights failed:', requestError);
      setError('Could not generate insights for this statement.');
    } finally {
      setInsightsLoading(false);
    }
  };

  return (
    <section className="flex-1 overflow-y-auto px-6 py-6">
      <div className="max-w-4xl mx-auto">
        <div className="mb-6">
          <h2 className="text-lg font-semibold text-[#1a1a1e]">Quick Analysis</h2>
          <p className="text-xs text-[#73737c] mt-1">
            Review a bank-statement CSV without adding transactions to your account.
          </p>
        </div>

        <div className="bg-[#f4f4f2] border border-[#e5e5e0] rounded-lg p-5">
          <label className="block text-xs font-medium text-[#1a1a1e] mb-2" htmlFor="quick-analysis-file">
            Bank statement CSV
          </label>
          <div className="flex flex-col sm:flex-row gap-3 sm:items-center">
            <input
              id="quick-analysis-file"
              type="file"
              accept=".csv,text/csv"
              onChange={(event) => {
                setFile(event.target.files?.[0] || null);
                setPreview(null);
                setError('');
                setAmountDirection('auto');
                setReport(null);
                setInsights(null);
                setAnswer(null);
              }}
              className="block w-full text-xs text-[#73737c] file:mr-3 file:px-3 file:py-2 file:rounded file:border-0 file:bg-[#e8e8e3] file:text-[#1a1a1e] file:text-xs file:font-medium hover:file:bg-[#deded8]"
            />
            <button
              type="button"
              onClick={() => previewStatement()}
              disabled={!file || loading}
              className="shrink-0 px-3 py-2 text-xs font-medium rounded bg-[#1a1a1e] text-white disabled:bg-[#b8b8b4] disabled:cursor-not-allowed hover:opacity-90 transition"
            >
              {loading ? 'Reading…' : 'Review file'}
            </button>
          </div>
          <p className="text-[11px] text-[#73737c] mt-3">
            This step is read-only. Nothing is saved until you explicitly import it later.
          </p>
          {error && <p className="text-xs text-red-600 mt-3">{error}</p>}
        </div>

        {preview && (
          <div className="mt-5 space-y-4">
            <div className="bg-[#f4f4f2] border border-[#e5e5e0] rounded-lg p-4">
              <h3 className="text-xs font-semibold text-[#1a1a1e]">File check</h3>
              <p className="text-[11px] text-[#73737c] mt-1">
                {preview.validation.row_count} rows found. Detected fields: {Object.entries(preview.validation.detected_fields)
                  .filter(([, column]) => column)
                  .map(([field, column]) => `${field} (${column})`)
                  .join(', ') || 'none'}.
              </p>

              {preview.validation.issues.length > 0 && (
                <ul className="mt-3 space-y-1 text-xs text-amber-700 list-disc list-inside">
                  {preview.validation.issues.map((issue) => <li key={issue}>{issue}</li>)}
                </ul>
              )}

              {preview.validation.questions.map((question) => (
                <div key={question.id} className="mt-4 pt-3 border-t border-[#e5e5e0]">
                  <p className="text-xs font-medium text-[#1a1a1e]">{question.prompt}</p>
                  <div className="flex flex-wrap gap-2 mt-2">
                    {question.options.map((option) => (
                      <button
                        key={option.value}
                        type="button"
                        onClick={() => {
                          setAmountDirection(option.value);
                          previewStatement(option.value);
                        }}
                        className={`px-3 py-1.5 rounded text-xs border transition ${
                          amountDirection === option.value
                            ? 'bg-[#1a1a1e] text-white border-[#1a1a1e]'
                            : 'bg-white text-[#1a1a1e] border-[#d6d6d0] hover:bg-[#e8e8e3]'
                        }`}
                      >
                        {option.label}
                      </button>
                    ))}
                  </div>
                </div>
              ))}

              {preview.validation.can_analyze && (
                <button
                  type="button"
                  onClick={generateReport}
                  disabled={reportLoading}
                  className="mt-4 px-3 py-2 text-xs font-medium rounded bg-teal-800 text-white hover:bg-teal-900 disabled:bg-[#b8b8b4] disabled:cursor-not-allowed transition"
                >
                  {reportLoading ? 'Calculating…' : 'Generate analysis report'}
                </button>
              )}
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
              <div className="p-4 bg-[#f4f4f2] border border-[#e5e5e0] rounded-lg">
                <p className="text-[10px] uppercase tracking-wider text-[#73737c]">Detected records</p>
                <p className="text-lg font-semibold text-[#1a1a1e] mt-1">{preview.total}</p>
              </div>
              <div className="p-4 bg-[#f4f4f2] border border-[#e5e5e0] rounded-lg">
                <p className="text-[10px] uppercase tracking-wider text-[#73737c]">Ready to analyze</p>
                <p className="text-lg font-semibold text-teal-800 mt-1">{preview.new_transactions}</p>
              </div>
              <div className="p-4 bg-[#f4f4f2] border border-[#e5e5e0] rounded-lg">
                <p className="text-[10px] uppercase tracking-wider text-[#73737c]">Already imported</p>
                <p className="text-lg font-semibold text-[#1a1a1e] mt-1">{preview.duplicates}</p>
              </div>
            </div>

            {preview.skipped_invalid_date > 0 && (
              <p className="text-xs text-amber-700">
                {preview.skipped_invalid_date} row(s) skipped due to invalid or future dates.
              </p>
            )}

            <div className="bg-[#f4f4f2] border border-[#e5e5e0] rounded-lg overflow-hidden">
              <div className="px-4 py-3 border-b border-[#e5e5e0]">
                <h3 className="text-xs font-semibold text-[#1a1a1e]">Detected transactions</h3>
                <p className="text-[11px] text-[#73737c] mt-0.5">Review these before generating insights.</p>
              </div>
              {preview.transactions.length === 0 ? (
                <p className="p-4 text-xs text-[#73737c]">No new records were detected in this file.</p>
              ) : (
                <div className="divide-y divide-[#e5e5e0]">
                  {preview.transactions.slice(0, 10).map((transaction, index) => (
                    <div key={`${transaction.date}-${transaction.description}-${index}`} className="flex items-center justify-between gap-4 px-4 py-3">
                      <div className="min-w-0">
                        <p className="text-xs font-medium text-[#1a1a1e] truncate">{transaction.description}</p>
                        <p className="text-[11px] text-[#73737c] mt-0.5">{transaction.date} · {transaction.category}</p>
                      </div>
                      <span className="shrink-0 text-xs font-mono text-[#1a1a1e]">₹{Number(transaction.amount).toLocaleString()}</span>
                    </div>
                  ))}
                  {preview.transactions.length > 10 && (
                    <p className="px-4 py-3 text-[11px] text-[#73737c]">Showing the first 10 of {preview.transactions.length} detected records.</p>
                  )}
                </div>
              )}
            </div>

            {report && (
              <div className="space-y-4">
                <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
                  {[
                    ['Income', report.income, 'text-teal-800'],
                    ['Expenses', report.expenses, 'text-[#1a1a1e]'],
                    ['Savings', report.savings, 'text-[#1a1a1e]'],
                    ['Available balance', report.available_balance, 'text-teal-800'],
                  ].map(([label, amount, colour]) => (
                    <div key={label} className="p-4 bg-[#f4f4f2] border border-[#e5e5e0] rounded-lg">
                      <p className="text-[10px] uppercase tracking-wider text-[#73737c]">{label}</p>
                      <p className={`text-base font-semibold font-mono mt-1 ${colour}`}>₹{Number(amount).toLocaleString()}</p>
                    </div>
                  ))}
                </div>

                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                  <div className="bg-[#f4f4f2] border border-[#e5e5e0] rounded-lg overflow-hidden">
                    <div className="px-4 py-3 border-b border-[#e5e5e0]">
                      <h3 className="text-xs font-semibold text-[#1a1a1e]">Spending by category</h3>
                    </div>
                    {report.category_breakdown.length === 0 ? (
                      <p className="p-4 text-xs text-[#73737c]">No expenses were detected.</p>
                    ) : report.category_breakdown.slice(0, 5).map((item) => (
                      <div key={item.category} className="flex justify-between px-4 py-2.5 text-xs border-b border-[#e5e5e0] last:border-b-0">
                        <span className="text-[#73737c]">{item.category}</span>
                        <span className="font-mono text-[#1a1a1e]">₹{Number(item.amount).toLocaleString()}</span>
                      </div>
                    ))}
                  </div>

                  <div className="bg-[#f4f4f2] border border-[#e5e5e0] rounded-lg overflow-hidden">
                    <div className="px-4 py-3 border-b border-[#e5e5e0]">
                      <h3 className="text-xs font-semibold text-[#1a1a1e]">Largest expenses</h3>
                    </div>
                    {report.largest_expenses.length === 0 ? (
                      <p className="p-4 text-xs text-[#73737c]">No expenses were detected.</p>
                    ) : report.largest_expenses.map((item, index) => (
                      <div key={`${item.description}-${index}`} className="flex justify-between gap-3 px-4 py-2.5 text-xs border-b border-[#e5e5e0] last:border-b-0">
                        <span className="text-[#73737c] truncate">{item.description}</span>
                        <span className="font-mono text-[#1a1a1e] shrink-0">₹{Number(item.amount).toLocaleString()}</span>
                      </div>
                    ))}
                  </div>
                </div>

                {report.recurring_expenses.length > 0 && (
                  <div className="bg-[#f4f4f2] border border-[#e5e5e0] rounded-lg p-4">
                    <h3 className="text-xs font-semibold text-[#1a1a1e]">Potential recurring expenses</h3>
                    <p className="text-[11px] text-[#73737c] mt-1">
                      {report.recurring_expenses.slice(0, 3).map((item) => `${item.description} (${item.occurrences} payments, ₹${Number(item.total).toLocaleString()})`).join(' · ')}
                    </p>
                  </div>
                )}

                {report.undated_transactions > 0 && (
                  <p className="text-[11px] text-amber-700">
                    {report.undated_transactions} transaction(s) had no valid date and were excluded from monthly comparisons.
                  </p>
                )}

                <div className="bg-[#e8e8e3] border border-[#deded8] rounded-lg p-4">
                  <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
                    <div>
                      <h3 className="text-xs font-semibold text-[#1a1a1e]">AI statement insights</h3>
                      <p className="text-[11px] text-[#73737c] mt-1">Generated from the calculated report, not the raw file.</p>
                    </div>
                    <button
                      type="button"
                      onClick={generateInsights}
                      disabled={insightsLoading}
                      className="shrink-0 px-3 py-2 text-xs font-medium rounded bg-[#1a1a1e] text-white hover:opacity-90 disabled:bg-[#b8b8b4] disabled:cursor-not-allowed transition"
                    >
                      {insightsLoading ? 'Generating…' : 'Generate insights'}
                    </button>
                  </div>

                  {insights && (
                    <div className="mt-4 pt-4 border-t border-[#d6d6d0] text-xs text-[#1a1a1e] leading-relaxed">
                      <ReactMarkdown>{insights.insights}</ReactMarkdown>
                      {insights.source === 'local_fallback' && (
                        <p className="text-[10px] text-[#73737c] mt-3">AI service was unavailable, so these are verified local observations.</p>
                      )}
                    </div>
                  )}
                </div>

                <div className="bg-[#f4f4f2] border border-[#e5e5e0] rounded-lg p-4">
                  <h3 className="text-xs font-semibold text-[#1a1a1e]">Ask about this statement</h3>
                  <p className="text-[11px] text-[#73737c] mt-1">
                    Ask questions such as “Can I afford ₹20,000?” Answers use this uploaded statement only and do not change saved finances.
                  </p>
                  <div className="flex flex-col sm:flex-row gap-2 mt-3">
                    <input
                      value={question}
                      onChange={(event) => setQuestion(event.target.value)}
                      onKeyDown={(event) => {
                        if (event.key === 'Enter') askStatementQuestion();
                      }}
                      placeholder="Ask a question about this statement"
                      className="flex-1 bg-white border border-[#d6d6d0] rounded px-3 py-2 text-xs text-[#1a1a1e] placeholder-[#73737c] focus:outline-none focus:border-[#1a1a1e]"
                    />
                    <button
                      type="button"
                      onClick={askStatementQuestion}
                      disabled={!question.trim() || questionLoading}
                      className="px-3 py-2 text-xs font-medium rounded bg-[#1a1a1e] text-white hover:opacity-90 disabled:bg-[#b8b8b4] disabled:cursor-not-allowed transition"
                    >
                      {questionLoading ? 'Answering…' : 'Ask'}
                    </button>
                  </div>
                  {answer && (
                    <div className="mt-4 pt-4 border-t border-[#e5e5e0] text-xs text-[#1a1a1e] leading-relaxed">
                      <p className="font-medium mb-2">{answer.question}</p>
                      <ReactMarkdown>{answer.response}</ReactMarkdown>
                      <p className="text-[10px] text-[#73737c] mt-3">
                        {answer.source === 'advisor'
                          ? 'AI Advisor response based on verified statement calculations.'
                          : 'AI service was unavailable, so this answer uses verified local calculations.'}
                      </p>
                    </div>
                  )}
                </div>

                {preview.transactions.length > 0 && (
                  <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 border border-[#e5e5e0] rounded-lg p-4 bg-white">
                    <div>
                      <h3 className="text-xs font-semibold text-[#1a1a1e]">Ready to save these transactions?</h3>
                      <p className="text-[11px] text-[#73737c] mt-1">Only {preview.transactions.length} new transaction(s) will be imported after confirmation.</p>
                    </div>
                    <button
                      type="button"
                      onClick={importStatementTransactions}
                      disabled={importLoading}
                      className="shrink-0 px-3 py-2 text-xs font-medium rounded border border-teal-800 text-teal-800 hover:bg-teal-50 disabled:opacity-50 disabled:cursor-not-allowed transition"
                    >
                      {importLoading ? 'Importing…' : 'Import transactions'}
                    </button>
                  </div>
                )}
              </div>
            )}
          </div>
        )}
      </div>
    </section>
  );
};

const BudgetsPage = ({ budgets, transactions, selectedMonth }) => {
  return (
    <section className="flex-1 overflow-y-auto px-6 py-6">
      <div className="max-w-4xl mx-auto">

        <div className="mb-6">
          <h2 className="text-lg font-semibold text-[#1a1a1e]">
            Budgets
          </h2>

          <p className="text-xs text-[#73737c] mt-1">
            Track your spending against your limits · {formatMonthLabel(selectedMonth)}
          </p>
        </div>

        <div className="space-y-3">

          {budgets.length === 0 ? (
            <div className="bg-[#f4f4f2] border border-[#e5e5e0] rounded p-10 text-center text-sm text-[#73737c]">
              No budgets created yet.
            </div>
          ) : (
            budgets.map((budget) => {

              const spent = transactions
                .filter(
                  (transaction) =>
                    transaction.type === "expense" &&
                    typeof transaction.date === "string" &&
                    transaction.date.startsWith(selectedMonth) &&
                    transaction.category?.toLowerCase() ===
                      budget.category?.toLowerCase()
                )
                .reduce(
                  (total, transaction) =>
                    total + Number(transaction.amount),
                  0
                );

              const percentage = budget.amount
                ? (spent / budget.amount) * 100
                : 0;

              const progress = Math.min(percentage, 100);

              let status = "Within budget";

              if (percentage > 100) {
                status = "Over budget";
              } else if (percentage >= 80) {
                status = "Near limit";
              }

              const remaining = budget.amount - spent;

              return (
                <div
                  key={budget.id}
                  className="bg-[#f4f4f2] border border-[#e5e5e0] rounded px-4 py-4"
                >

                  {/* Header */}
                  <div className="flex justify-between items-center">

                    <div>
                      <p className="text-sm font-medium text-[#1a1a1e]">
                        {budget.category}
                      </p>

                      <p className="text-xs text-[#73737c] mt-1">
                        ₹{Number(spent).toLocaleString()} spent of ₹
                        {Number(budget.amount).toLocaleString()}
                      </p>
                    </div>

                    <span className="text-sm font-semibold text-[#1a1a1e]">
                      {percentage.toFixed(0)}%
                    </span>

                  </div>

                  {/* Progress bar */}
                  <div className="w-full h-2 bg-[#e5e5e0] rounded-full mt-4 overflow-hidden">
                    <div
                      className="h-full bg-teal-700 rounded-full transition-all"
                      style={{
                        width: `${progress}%`
                      }}
                    />
                  </div>

                  {/* Bottom information */}
                  <div className="flex justify-between items-center mt-2">

                    <p className="text-[11px] text-[#73737c]">
                      {remaining >= 0
                        ? `₹${remaining.toLocaleString()} remaining`
                        : `₹${Math.abs(remaining).toLocaleString()} over`}
                    </p>

                    <p className="text-[11px] font-medium text-[#73737c]">
                      {status}
                    </p>

                  </div>

                </div>
              );
            })
          )}

        </div>
      </div>
    </section>
  );
};
const GoalsPage = ({ goals, refreshDashboard }) => {
  const handleDeleteGoal = async (goalId) => {
  const confirmed = window.confirm(
    "Are you sure you want to delete this goal?"
  );

  if (!confirmed) return;

  try {
    const res = await fetch(
      `http://127.0.0.1:8000/goals/${goalId}`,
      {
        method: "DELETE",
      }
    );

    if (!res.ok) {
      throw new Error("Failed to delete goal");
    }

    await refreshDashboard();
  } catch (error) {
    console.error("Delete goal failed:", error);
    alert("Could not delete the goal.");
  }
};
  return (
    <section className="flex-1 overflow-y-auto px-6 py-6">
      <div className="max-w-4xl mx-auto">

        <div className="mb-6">
          <h2 className="text-lg font-semibold text-[#1a1a1e]">
            Goals
          </h2>

          <p className="text-xs text-[#73737c] mt-1">
            Track your savings goals and progress
          </p>
        </div>

        <div className="space-y-3">

          {goals.length === 0 ? (
            <div className="bg-[#f4f4f2] border border-[#e5e5e0] rounded p-10 text-center text-sm text-[#73737c]">
              No goals created yet.
            </div>
          ) : (
            goals.map((goal) => {

              const progress = goal.target
                ? Math.min((goal.current / goal.target) * 100, 100)
                : 0;

              return (
                <div
                  key={goal.id}
                  className="bg-[#f4f4f2] border border-[#e5e5e0] rounded px-4 py-4"
                >

                  <div className="flex justify-between items-center">

                    <div>
                      <p className="text-sm font-medium text-[#1a1a1e]">
                        {goal.name}
                      </p>

                      <p className="text-xs text-[#73737c] mt-1">
                        ₹{Number(goal.current).toLocaleString()} of ₹
                        {Number(goal.target).toLocaleString()}
                      </p>
                    </div>

                    <span className="text-sm font-semibold text-[#1a1a1e]">
                      {progress.toFixed(0)}%
                    </span>
                     <button
      type="button"
      onClick={() => handleDeleteGoal(goal.id)}
      className="text-xs text-red-600 hover:text-red-700 font-medium"
    >
      Delete
    </button>
                  </div>

                  <div className="w-full h-2 bg-[#e5e5e0] rounded-full mt-4 overflow-hidden">
                    <div
                      className="h-full bg-teal-700 rounded-full"
                      style={{ width: `${progress}%` }}
                    />
                  </div>

                  {goal.deadline && (
                    <p className="text-[11px] text-[#73737c] mt-2">
                      Deadline: {goal.deadline}
                    </p>
                  )}

                </div>
              );
            })
          )}

        </div>
      </div>
    </section>
  );
};

export default function App() {
  const [activeTab, setActiveTab] = useState('overview');
  const [mobileOpen, setMobileOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [csvFile, setCsvFile] = useState(null);
  const [csvPreview, setCsvPreview] = useState(null);
  const [csvLoading, setCsvLoading] = useState(false);
  const [showCsvModal, setShowCsvModal] = useState(false);
  const [selectedMonth, setSelectedMonth] = useState(getCurrentMonth);
  const [metrics, setMetrics] = useState({
    balance: 0,
    income: 0,
    expenses: 0,
    savings: 0,
  });

  const [messages, setMessages] = useState([]);
  const [restoringChat, setRestoringChat] = useState(true);
  const [conversations, setConversations] = useState([]);
  const [historyLoading, setHistoryLoading] = useState(false);
  const messagesEndRef = useRef(null);
  const [activeConversationId, setActiveConversationId] = useState(
    () => readStoredConversationId() || generateConversationId()
  );
  const conversationIdRef = useRef(activeConversationId);
  const [transactions, setTransactions] = useState([]);
  const [budgets, setBudgets] = useState([]);
  const [goals, setGoals] = useState([]);
  const loadSummary = async () => {
  try {
    const res = await fetch(
      `http://127.0.0.1:8000/summary?month=${selectedMonth}`
    );
    const data = await res.json();

    setMetrics({
      balance: data.remaining,
      income: data.income,
      expenses: data.expenses,
      savings: data.savings,
    });
  } catch (error) {
    console.error("Failed to load financial summary:", error);
  }
};

const loadTransactions = async () => {
  try {
    const res = await fetch("http://127.0.0.1:8000/transactions");
    const data = await res.json();

    setTransactions(data);
  } catch (error) {
    console.error("Failed to load transactions:", error);
  }
};

const loadAvailableMonths = async () => {
  try {
    const res = await fetch("http://127.0.0.1:8000/available-months");
    const data = await res.json();

    setAvailableMonths(data);
  } catch (error) {
    console.error("Failed to load available months:", error);
  }
};

const loadBudgets = async () => {
  try {
    const res = await fetch("http://127.0.0.1:8000/budgets");
    const data = await res.json();

    setBudgets(data);
  } catch (error) {
    console.error("Failed to load budgets:", error);
  }
};  

const loadGoals = async () => {
  try {
    const res = await fetch("http://127.0.0.1:8000/goals");
    const data = await res.json();

    setGoals(data);
  } catch (error) {
    console.error("Failed to load goals:", error);
  }
};

const previewCSV = async () => {
  if (!csvFile) return;

  setCsvLoading(true);

  try {
    const formData = new FormData();
    formData.append("file", csvFile);

    const res = await fetch(
      "http://127.0.0.1:8000/preview-csv",
      {
        method: "POST",
        body: formData,
      }
    );

    if (!res.ok) {
      alert(await getResponseErrorMessage(res, "Could not read the CSV file."));
      return;
    }

    const data = await res.json();

    setCsvPreview(data);
  } catch (error) {
    console.error("CSV preview failed:", error);
    alert("Could not read the CSV file.");
  } finally {
    setCsvLoading(false);
  }
};
const importCSV = async () => {
  if (!csvFile) return;

  setCsvLoading(true);

  try {
    const formData = new FormData();
    formData.append("file", csvFile);

    const res = await fetch(
      "http://127.0.0.1:8000/import-csv",
      {
        method: "POST",
        body: formData,
      }
    );

    if (!res.ok) {
      alert(await getResponseErrorMessage(res, "Could not import the CSV file."));
      return;
    }

    const data = await res.json();
    const previewRows = csvPreview?.transactions;

    await refreshDashboard();

    setCsvFile(null);
    setCsvPreview(null);
    setShowCsvModal(false);

    if (typeof data.imported !== "number") {
      alert("Could not import the CSV file.");
      return;
    }

    const prompted = promptMonthSwitchAfterImport({
      importedCount: data.imported,
      previewRows,
      selectedMonth,
      onSwitchMonth: setSelectedMonth,
    });
    if (!prompted) {
      const skippedNote = data.skipped_invalid_date > 0
        ? ` ${data.skipped_invalid_date} skipped due to invalid or future date.`
        : "";
      alert(
        `${data.imported} transactions imported successfully.${skippedNote}`
      );
    }
  } catch (error) {
    console.error("CSV import failed:", error);
    alert("Could not import the CSV file.");
  } finally {
    setCsvLoading(false);
  }
};

const refreshDashboard = async () => {
  await Promise.all([
    loadSummary(),
    loadTransactions(),
    loadBudgets(),
    loadGoals(),
  ]);
};

const handleResetEverything = async () => {
  const confirmed = window.confirm(
    "Are you sure you want to reset everything?\n\nThis will permanently delete all transactions, budgets, and goals."
  );

  if (!confirmed) return;

  try {
    const res = await fetch(
      "http://127.0.0.1:8000/reset",
      {
        method: "POST",
      }
    );

    if (!res.ok) {
      throw new Error(await getResponseErrorMessage(res, "Could not reset the financial data."));
    }

    // Rotate conversation id, clear chat, and refresh history list
    const nextConversationId = generateConversationId();
    conversationIdRef.current = nextConversationId;
    setActiveConversationId(nextConversationId);
    writeStoredConversationId(nextConversationId);
    setMessages([]);
    setConversations([]);
    setLoading(false);

    // Refresh dashboard and conversation list
    await Promise.all([refreshDashboard(), loadConversations()]);

    alert("All financial data has been reset.");
  } catch (error) {
    console.error("Reset failed:", error);
    setLoading(false);
    alert(error?.message || "Could not reset the financial data.");
  }
};


useEffect(() => {
  loadSummary();
}, [selectedMonth]);

const loadConversations = async () => {
  setHistoryLoading(true);
  try {
    const res = await fetch("http://127.0.0.1:8000/conversations");
    if (!res.ok) {
      alert(await getResponseErrorMessage(res, "Could not load conversations."));
      return [];
    }
    const data = await res.json();
    const list = Array.isArray(data) ? data : [];
    setConversations(list);
    return list;
  } catch (error) {
    console.error("Failed to load conversations:", error);
    return [];
  } finally {
    setHistoryLoading(false);
  }
};

const openConversation = async (id, { silentNotFound = false } = {}) => {
  const res = await fetch(`http://127.0.0.1:8000/conversations/${encodeURIComponent(id)}`);
  if (res.status === 404 && silentNotFound) {
    return false;
  }
  if (!res.ok) {
    alert(await getResponseErrorMessage(res, "Could not open conversation."));
    return false;
  }
  const detail = await res.json();
  conversationIdRef.current = detail.id;
  setActiveConversationId(detail.id);
  writeStoredConversationId(detail.id);
  setMessages(buildUiMessagesFromConversation(detail));
  setLoading(false);
  return true;
};

const handleSelectConversation = async (id) => {
  setActiveTab("overview");
  setMobileOpen(false);
  await openConversation(id);
};

const startNewChat = () => {
  const nextId = generateConversationId();
  conversationIdRef.current = nextId;
  setActiveConversationId(nextId);
  writeStoredConversationId(nextId);
  setMessages([]);
  setLoading(false);
  setActiveTab("overview");
  setMobileOpen(false);
  loadConversations();
};

const handleDeleteConversation = async (e, id) => {
  e.stopPropagation();
  const confirmed = window.confirm("Delete this conversation?");
  if (!confirmed) return;

  try {
    const res = await fetch(
      `http://127.0.0.1:8000/conversations/${encodeURIComponent(id)}`,
      { method: "DELETE" }
    );
    if (!res.ok) {
      alert(await getResponseErrorMessage(res, "Could not delete conversation."));
      return;
    }
    setConversations((prev) => prev.filter((item) => item.id !== id));
    if (conversationIdRef.current === id) {
      startNewChat();
    } else {
      await loadConversations();
    }
  } catch (error) {
    console.error("Failed to delete conversation:", error);
    alert("Could not delete conversation.");
  }
};

useEffect(() => {
  loadTransactions();
  loadBudgets();
  loadGoals();

  const restoreChat = async () => {
    setRestoringChat(true);
    try {
      const storedId = readStoredConversationId();
      if (storedId) {
        const opened = await openConversation(storedId, { silentNotFound: true });
        if (opened) {
          await loadConversations();
          return;
        }
      }

      const list = await loadConversations();
      if (list.length > 0) {
        const opened = await openConversation(list[0].id);
        if (opened) return;
      }

      startNewChat();
    } catch (error) {
      console.error("Failed to restore chat:", error);
      startNewChat();
    } finally {
      setRestoringChat(false);
    }
  };

  restoreChat();
}, []);

console.log("Transactions:", transactions);

  const scrollToBottom = () => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  };

  useEffect(() => {
    scrollToBottom();
  }, [messages]);

 const handleSendMessage = async (userText) => {
  const text = userText.trim().toLowerCase();

  // Handle greetings without calling the backend
  if (
    ["hello", "hi", "hey", "hii", "hello there"].includes(text)
  ) {
    const timestamp = formatMessageTime(new Date().toISOString());

    setMessages((prev) => [
      ...prev,
      {
        sender: "user",
        text: userText,
        time: timestamp,
      },
      {
        sender: "assistant",
        text: "Hello! 👋 I'm your Finance Assistant. You can add transactions, create budgets or savings goals, or ask me questions about your finances.",
        time: timestamp,
      },
    ]);

    return;
  }

  const sentConversationId = conversationIdRef.current;
  const timestamp = formatMessageTime(new Date().toISOString());

  const userMsg = {
    sender: "user",
    text: userText,
    time: timestamp,
  };

  setMessages((prev) => [...prev, userMsg]);
  setLoading(true);

  try {
    const res = await fetch("http://127.0.0.1:8000/chat", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        message: userText,
        month: selectedMonth,
        conversation_id: sentConversationId,
      }),
    });

    if (!res.ok) {
      const error = new Error(await getResponseErrorMessage(res, "I couldn't connect to the finance backend. Please make sure the backend is running."));
      error.isHttpError = true;
      throw error;
    }

    const data = await res.json();
    if (conversationIdRef.current === sentConversationId) {
      if (data.conversation_id) {
        conversationIdRef.current = data.conversation_id;
        setActiveConversationId(data.conversation_id);
        writeStoredConversationId(data.conversation_id);
      }

      // Add AI response
      setMessages((prev) => [
        ...prev,
        {
          sender: "assistant",
          text: data.response,
          time: formatMessageTime(new Date().toISOString()),
        },
      ]);
      setLoading(false);
    }

    // Refresh dashboard data and conversation history
    await Promise.all([refreshDashboard(), loadConversations()]);

  } catch (err) {
    console.error("Chat request failed:", err);

    if (conversationIdRef.current === sentConversationId) {
      setMessages((prev) => [
        ...prev,
        {
          sender: "assistant",
          text: err?.isHttpError
            ? err.message
            : "I couldn't connect to the finance backend. Please make sure the backend is running.",
          time: formatMessageTime(new Date().toISOString()),
        },
      ]);
      setLoading(false);
    }
  }
};


  const availableMonths = buildAvailableMonths(transactions, selectedMonth);

  return (
    <div className="flex h-screen bg-[#f9f9f8] text-[#1a1a1e] font-sans overflow-hidden antialiased">
      <Sidebar
        activeTab={activeTab}
        setActiveTab={setActiveTab}
        mobileOpen={mobileOpen}
        setMobileOpen={setMobileOpen}
        onReset={handleResetEverything}
        conversations={conversations}
        activeConversationId={activeConversationId}
        conversationsLoading={historyLoading}
        onSelectConversation={handleSelectConversation}
        onNewChat={startNewChat}
        onDeleteConversation={handleDeleteConversation}
      />

      <main className="flex-1 flex flex-col h-full overflow-hidden bg-[#f9f9f8]">
        <Header
          onMobileMenuClick={() => setMobileOpen(true)}
          selectedMonth={selectedMonth}
          onMonthChange={setSelectedMonth}
          availableMonths={availableMonths}
        />
      {activeTab === "overview" && (
    <>
        <FinancialSummary metrics={metrics} />

        {/* Chat / Assistant Feed */}
        <section className="flex-1 overflow-y-auto px-4 md:px-6 py-5 flex flex-col justify-between">
          <div className="max-w-3xl w-full mx-auto flex-1 flex flex-col">
            <div className="relative flex items-center gap-2 mb-4 pb-2 border-b border-[#e5e5e0]">
              <IconSparkles />
              <span className="text-xs font-semibold text-[#1a1a1e]">Finance Assistant</span>
              <span className="w-1.5 h-1.5 rounded-full bg-teal-700 ml-auto" />
              <button
                type="button"
                onClick={startNewChat}
                className="text-xs font-medium text-[#73737c] hover:text-[#1a1a1e] px-2 py-1 rounded-md hover:bg-[#f0f0ec] transition"
              >
                New chat
              </button>
            </div>

            {restoringChat ? (
  <div className="my-auto text-center py-6 px-4 text-xs text-[#73737c]">
    Loading conversation...
  </div>
) : messages.length === 0 ? (
  <div className="my-auto text-center py-6 px-4">
    <h3 className="text-xs font-medium uppercase tracking-wider text-[#73737c]">
      Finance Assistant
    </h3>

    <p className="text-sm font-semibold text-[#1a1a1e] mt-1">
      How can I help with your finances?
    </p>

    <p className="text-xs text-[#73737c] mt-1 max-w-xs mx-auto">
      Track spending, review your budget, or explore a purchase.
    </p>

    <PromptSuggestions
      onSelect={(action) => handleSendMessage(action)}
    />
  </div>
) : (
  <div className="flex-1">
    {messages.map((msg, idx) => (
      <MessageItem key={idx} msg={msg} />
    ))}

    <div ref={messagesEndRef} />
  </div>
)}

{loading && (
  <div className="flex items-center gap-2 text-xs text-[#73737c] italic p-2">
    <span>Processing financial context...</span>
  </div>
)}
          </div>
        </section>
            <ChatInput
        onSend={handleSendMessage}
        loading={loading}
      />
    </>
  )}
      {activeTab === "transactions" && (
        <TransactionsPage
          transactions={transactions}
          selectedMonth={selectedMonth}
          refreshDashboard={refreshDashboard}
          onImportCSV={() => {
            setShowCsvModal(true);
          }}
        />
      )}
      {activeTab === "budgets" && (
        <BudgetsPage
          budgets={budgets}
          transactions={transactions}
          selectedMonth={selectedMonth}
        />
      )}
{activeTab === "goals" && (
  <GoalsPage goals={goals}
    refreshDashboard={refreshDashboard}
  />
)}
      {activeTab === "recurring" && (
        <RecurringPage
          apiBase={API_BASE}
          refreshDashboard={refreshDashboard}
        />
      )}
      {activeTab === "quick-analysis" && (
        <QuickAnalysisPage
          onImportComplete={refreshDashboard}
          selectedMonth={selectedMonth}
          onSelectMonth={setSelectedMonth}
        />
      )}
      </main>
      {showCsvModal && (
  <div className="fixed inset-0 z-[9999] bg-black/50 flex items-center justify-center p-4">

    <div className="bg-white w-full max-w-2xl rounded-2xl shadow-2xl p-6">

      {/* Header */}
      <div className="flex items-center justify-between mb-5">
        <div>
          <h2 className="text-lg font-semibold text-[#1a1a1e]">
            Import Transactions
          </h2>

          <p className="text-xs text-[#73737c] mt-1">
            Upload a CSV file to automatically detect and import transactions.
          </p>
        </div>

        <button
          type="button"
          onClick={() => {
            setShowCsvModal(false);
            setCsvFile(null);
            setCsvPreview(null);
          }}
          className="text-xl text-[#73737c] hover:text-[#1a1a1e]"
        >
          ×
        </button>
      </div>

      {/* File picker */}
      <label className="block border-2 border-dashed border-[#d9d9d3] rounded-xl p-8 text-center cursor-pointer hover:bg-[#fafaf8] transition">

        <input
          type="file"
          accept=".csv"
          className="hidden"
          onChange={(e) => {
            setCsvFile(e.target.files?.[0] || null);
            setCsvPreview(null);
          }}
        />

        <p className="text-sm font-medium text-[#1a1a1e]">
          {csvFile
            ? csvFile.name
            : "Click to select a CSV file"}
        </p>

        <p className="text-xs text-[#73737c] mt-1">
          CSV files only
        </p>

      </label>

      {/* Preview button */}
      {csvFile && !csvPreview && (
        <button
          type="button"
          onClick={previewCSV}
          disabled={csvLoading}
          className="w-full mt-4 py-2.5 rounded-lg bg-[#1a1a1e] text-white text-sm font-medium disabled:opacity-50"
        >
          {csvLoading
            ? "Analyzing CSV..."
            : "Preview Transactions"}
        </button>
      )}

      {/* Preview */}
      {csvPreview && (
        <div className="mt-5">

          <div className="grid grid-cols-3 gap-3 mb-5">

            <div className="bg-[#f4f4f2] rounded-lg p-3">
              <p className="text-xs text-[#73737c]">
                Detected
              </p>
              <p className="text-lg font-semibold">
                {csvPreview.total}
              </p>
            </div>

            <div className="bg-[#f4f4f2] rounded-lg p-3">
              <p className="text-xs text-[#73737c]">
                New
              </p>
              <p className="text-lg font-semibold">
                {csvPreview.new_transactions}
              </p>
            </div>

            <div className="bg-[#f4f4f2] rounded-lg p-3">
              <p className="text-xs text-[#73737c]">
                Duplicates
              </p>
              <p className="text-lg font-semibold">
                {csvPreview.duplicates}
              </p>
            </div>

          </div>

          {csvPreview.skipped_invalid_date > 0 && (
            <p className="text-xs text-amber-700 mb-3">
              {csvPreview.skipped_invalid_date} row(s) skipped due to invalid or future dates.
            </p>
          )}

          <div className="max-h-64 overflow-y-auto border border-[#e5e5e0] rounded-lg">

            {csvPreview.transactions.map((transaction, index) => (
              <div
                key={index}
                className="flex items-center justify-between px-4 py-3 border-b border-[#eeeeea] last:border-b-0"
              >

                <div>
                  <p className="text-sm font-medium">
                    {transaction.description}
                  </p>

                  <p className="text-xs text-[#73737c]">
                    {transaction.date} · {transaction.category}
                  </p>
                </div>

                <span className="text-sm font-semibold">
                  ₹{Number(transaction.amount).toLocaleString("en-IN")}
                </span>

              </div>
            ))}

          </div>

          <button
            type="button"
            onClick={importCSV}
            disabled={
              csvLoading ||
              csvPreview.new_transactions === 0
            }
            className="w-full mt-4 py-2.5 rounded-lg bg-[#1a1a1e] text-white text-sm font-medium disabled:opacity-50"
          >
            {csvLoading
              ? "Importing..."
              : `Import ${csvPreview.new_transactions} Transactions`}
          </button>

        </div>
      )}

    </div>
  </div>
)}
    </div>
  );
}
