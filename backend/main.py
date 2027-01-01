from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import (
    BaseModel, ConfigDict, Field, ValidationError, field_validator,
    model_validator
)
from datetime import date, datetime, timedelta, timezone
from typing import Literal
import json
import logging
import time
import traceback
import re
import string
import math
from fastapi import UploadFile, File, Form
import tempfile
import os
from typing import Any
from uuid import uuid4

from csv_importer import import_csv, preview_csv, inspect_csv, is_duplicate, normalize_date
from date_utils import (
    today_ist,
    validate_chat_transaction_date,
    validate_goal_deadline,
)
from money_parser import (
    extract_purchase_item,
    extract_requested_context,
    has_transaction_write_intent,
    is_price_or_bare_amount_message,
    parse_money_amount,
)
from pending_workflows import (
    PENDING_WORKFLOW_TTL,
    PendingWorkflow,
    PendingWorkflowStore,
    is_cancel_message,
)
from quick_analysis import build_quick_report, build_fallback_insights

from crew import run_analyzer
from config import get_llm
from database.db import init_db
import database.recurring as recurring_db
from database.recurring import (
    DuplicateRecurringRule,
    add_recurring_rule,
    delete_recurring_rule,
    end_recurring_rule,
    ensure_recurring_posted,
    get_recurring_overview,
    get_recurring_rule,
    get_recurring_rules,
    pause_recurring_rule,
    resume_recurring_rule,
    update_recurring_rule,
)
from database.operations import (
    clean_goal_name,
    normalize_goal_name,
    add_transaction,
    add_transactions,
    add_budget,
    add_goal,
    delete_goal,
    reset_all_data,
    update_goal_progress,
    find_goal_by_name,
    find_goals_for_contribution,
    get_goal_by_id,
    update_transaction,
    delete_transaction,
    get_transaction_by_id,
    get_transactions,
    get_available_months,
    get_budgets,
    get_goals,
    get_financial_summary,
    save_chat_turn,
    list_conversations,
    get_conversation_detail,
    delete_conversation,
)
from agents.planner import calculate_plan
from agents.advisor import create_advisor, create_advisor_task
from crewai import Crew, Process
from response_builder import (
    format_amount,
    transaction_response,
    budget_response,
    goal_response,
    update_response,
    delete_response
)

app = FastAPI()
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)   
init_db()
llm = get_llm()

_LOG_LEVEL_NAME = os.getenv("LOG_LEVEL", "INFO").upper()
_LOG_LEVEL = getattr(logging, _LOG_LEVEL_NAME, logging.INFO)
logger = logging.getLogger("finwise")
logger.setLevel(_LOG_LEVEL)
if not logger.handlers:
    _log_handler = logging.StreamHandler()
    _log_handler.setLevel(_LOG_LEVEL)
    _log_handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    logger.addHandler(_log_handler)


def _log_step_failure(step: str, exc: BaseException, started_at: float) -> None:
    elapsed_ms = (time.perf_counter() - started_at) * 1000.0
    tb = traceback.extract_tb(exc.__traceback__)
    if tb:
        last_frame = tb[-1]
        file_name = os.path.basename(last_frame.filename)
        line_no = last_frame.lineno
    else:
        file_name = "unknown"
        line_no = 0
    logger.warning(
        "step=%s error=%s elapsed_ms=%.1f location=%s:%d",
        step,
        type(exc).__name__,
        elapsed_ms,
        file_name,
        line_no,
    )


def _safe_ensure_recurring_posted() -> None:
    started_at = time.perf_counter()
    try:
        ensure_recurring_posted()
    except Exception as exc:
        _log_step_failure("recurring_catchup", exc, started_at)


_safe_ensure_recurring_posted()

# Pending workflows are scoped to one browser conversation rather than shared
# by every visitor to the API. They are intentionally short lived and are never
# persisted as financial data.
pending_workflows = PendingWorkflowStore(ttl=PENDING_WORKFLOW_TTL)


class TransactionPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str | None = Field(default=None, max_length=300)
    amount: float | None = None
    type: Literal["income", "expense", "transfer", "refund", "saving"]
    category: str | None = None
    frequency: Literal["one_time", "recurring", "variable_recurring", "emi"] = "one_time"
    date: str | None = None
    total_amount: float | None = None
    installment_amount: float | None = None
    installments_total: int | None = None
    installments_paid: int = 0

    @field_validator("amount", "total_amount", "installment_amount")
    @classmethod
    def amounts_must_be_positive(cls, value: float | None):
        if value is not None and value <= 0:
            raise ValueError("Amounts must be greater than zero.")
        return value

    @field_validator("installments_total", "installments_paid")
    @classmethod
    def installments_cannot_be_negative(cls, value: int | None):
        if value is not None and value < 0:
            raise ValueError("Installments cannot be negative.")
        return value


class BudgetPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: str = Field(min_length=1, max_length=100)
    amount: float | None = None

    @field_validator("amount")
    @classmethod
    def amount_must_be_positive(cls, value: float | None):
        if value is not None and value <= 0:
            raise ValueError("Budget amount must be greater than zero.")
        return value


class GoalPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=150)
    target: float | None = None
    current: float | None = 0
    deadline: str | None = None

    @field_validator("target", "current")
    @classmethod
    def goal_amounts_cannot_be_negative(cls, value: float | None):
        if value is not None and value < 0:
            raise ValueError("Goal amounts cannot be negative.")
        return value


class TransactionUpdatePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str | None = Field(default=None, min_length=1, max_length=300)
    amount: float | None = None
    category: str | None = Field(default=None, min_length=1, max_length=100)
    frequency: Literal["one_time", "recurring", "variable_recurring", "emi"] | None = None
    date: str | None = None
    type: str | None = None
    goal_id: int | None = None

    @field_validator("amount")
    @classmethod
    def updated_amount_must_be_positive(cls, value: float | None):
        if value is not None and value <= 0:
            raise ValueError("Amount must be greater than zero.")
        return value

    @model_validator(mode="after")
    def requires_a_change(self):
        if not self.model_fields_set:
            raise ValueError("At least one transaction field must be updated.")
        return self


class AnalyzerPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    intent: Literal[
        "add_transaction", "add_budget", "add_goal", "contribute_goal",
        "analyze", "affordability", "what_if", "recurring", "goals",
        "budget", "update", "delete", "question"
    ]
    transactions: list[TransactionPayload] = Field(default_factory=list)
    budget: BudgetPayload | None = None
    goal: GoalPayload | None = None
    transaction_id: int | None = Field(default=None, gt=0)
    update: TransactionUpdatePayload | None = None
    amount: float | None = None
    question: str | None = None

    @field_validator("amount")
    @classmethod
    def optional_amount_must_be_positive(cls, value: float | None):
        if value is not None and value <= 0:
            raise ValueError("Amount must be greater than zero.")
        return value


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2_000)
    month: str = None
    conversation_id: str | None = Field(default=None, min_length=8, max_length=128)


class RecurringRuleCreatePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str
    amount: float
    type: str
    category: str | None = None
    frequency: str
    start_date: str | None = None
    end_date: str | None = None
    is_variable: bool = False


class RecurringRuleUpdatePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    amount: float | None = None
    category: str | None = None
    end_date: str | None = None


def transaction_needs_description(transaction):
    description = transaction.get("description")
    return not description or str(description).strip().lower() in {
        "none", "null", "unknown"
    }


def apply_explicit_income_description(transaction, user_message):
    """Use an income label the user already stated instead of asking again."""
    if (
        not transaction_needs_description(transaction)
        or transaction.get("type") != "income"
    ):
        return

    message = user_message.lower()

    if "salary" in message:
        transaction["description"] = "Salary"


def missing_description_question(transaction):
    amount = format_amount(transaction.get("amount", 0))
    transaction_type = transaction.get("type")

    if transaction_type == "income":
        return (
            f"What is the source of this {amount} income? "
            "For example: salary, internship, freelance work, or scholarship."
        )

    if transaction_type == "expense":
        return f"What was this {amount} expense for?"

    if transaction_type == "refund":
        return f"What was the source of this {amount} refund?"

    return f"Please provide a description for this {amount} transaction."


def _transaction_label_for_prompt(transaction: dict[str, Any]) -> str | None:
    for key in ("description", "category"):
        value = transaction.get(key)
        if value and str(value).strip().lower() not in {"none", "null", "unknown"}:
            return str(value).strip()
    return None


def missing_amount_question(transaction: dict[str, Any]) -> str:
    label = _transaction_label_for_prompt(transaction)
    if not label:
        return "How much was it?"

    transaction_type = transaction.get("type")
    if transaction_type == "expense":
        return f"How much did you spend on {label}?"
    if transaction_type == "income":
        return f"How much did you receive for {label}?"
    return f"How much was the {label}?"

def parse_agent_json(result):
    text = str(result).strip()

    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")

        if start != -1 and end != -1:
            return json.loads(text[start:end + 1])

        raise ValueError("Analyzer returned invalid JSON.")


def validate_analyzer_payload(data):
    """Reject malformed or unsafe model output before it reaches persistence."""
    try:
        return AnalyzerPayload.model_validate(data).model_dump()
    except ValidationError as error:
        raise ValueError("Analyzer returned invalid financial data.") from error


def default_transaction_category(transaction_type: str | None) -> str:
    categories = {
        "income": "Income",
        "expense": "Other",
        "saving": "Savings",
        "refund": "Refund",
        "transfer": "Transfer",
    }
    return categories.get(transaction_type or "", "Other")


def prepare_transaction(transaction: dict[str, Any]) -> dict[str, Any]:
    if not transaction.get("category"):
        transaction["category"] = default_transaction_category(transaction.get("type"))
    if not transaction.get("date"):
        transaction["date"] = str(today_ist())
    return transaction


def finalize_and_save_transaction(transaction: dict[str, Any]) -> dict[str, Any]:
    prepare_transaction(transaction)
    add_transaction(transaction)
    return transaction


def _transaction_duplicate_key(
    transaction: dict[str, Any],
) -> tuple[str, str, float, str]:
    desc = " ".join(str(transaction.get("description") or "").strip().lower().split())
    return (
        str(transaction.get("date") or ""),
        desc,
        float(transaction.get("amount") or 0),
        str(transaction.get("type") or ""),
    )


def invalid_date_question(transaction: dict[str, Any]) -> str:
    desc = (transaction.get("description") or "").strip() or (transaction.get("type") or "transaction")
    amount_text = format_amount(transaction.get("amount", 0))
    bad_date = transaction.get("date")
    return (
        f"The date '{bad_date}' for {desc} ({amount_text}) is not valid "
        "(must be a real date up to today and within 365 days). "
        "Please reply with YYYY-MM-DD, DD-MM-YYYY, DD/MM/YYYY, 'today', 'yesterday', or 'cancel'."
    )


def duplicate_confirmation_question(transaction: dict[str, Any]) -> str:
    desc = str(transaction.get("description") or "").strip()
    amount = format_amount(transaction.get("amount", 0))
    tx_date = transaction.get("date") or ""
    tx_type = transaction.get("type") or "transaction"
    return (
        f"This looks like a duplicate {tx_type}: {desc} ({amount} on {tx_date}). "
        "Do you still want to save it? Reply 'yes' to save, 'no' to skip, "
        "or 'cancel' to drop remaining items."
    )


_WEEKLY_PERIOD_RE = re.compile(
    r"\b(?:weekly|every\s+week|per\s+week|har\s+hafte|hafte\s+me)\b",
    re.IGNORECASE,
)
_YEARLY_PERIOD_RE = re.compile(
    r"\b(?:yearly|annual|annually|every\s+year|per\s+year|saalana|har\s+saal)\b",
    re.IGNORECASE,
)


def detect_recurring_period(message: str) -> Literal["weekly", "monthly", "yearly"]:
    """Detect weekly, yearly, or monthly recurring period from the user's message."""
    if not isinstance(message, str):
        return "monthly"
    if _WEEKLY_PERIOD_RE.search(message):
        return "weekly"
    if _YEARLY_PERIOD_RE.search(message):
        return "yearly"
    return "monthly"


def _is_recurring_rule_candidate(transaction: dict[str, Any]) -> bool:
    return (
        transaction.get("frequency") in {"recurring", "variable_recurring"}
        and transaction.get("type") in {"expense", "income"}
    )


def _start_recurring_rule_confirmation(
    transaction: dict[str, Any],
    original_message: str,
    month: str | None,
    conversation_id: str,
    *,
    prefix_text: str = "",
    transactions_added: int | None = None,
) -> dict[str, Any]:
    description = clean_goal_name(str(transaction.get("description") or "").strip())
    if not description:
        description = str(transaction.get("category") or transaction.get("type") or "Recurring payment").strip()
    tx_type = str(transaction["type"])
    amount = float(transaction["amount"])
    category = transaction.get("category")
    is_variable = transaction.get("frequency") == "variable_recurring"
    period = detect_recurring_period(original_message)
    today_d = recurring_db.today_ist()
    raw_date = transaction.get("date")
    start_date_str = str(raw_date).strip() if raw_date is not None and str(raw_date).strip() else today_d.isoformat()

    norm_desc = normalize_goal_name(description)
    active_rules = get_recurring_rules(status="active")
    existing = next(
        (
            r for r in active_rules
            if r["normalized_description"] == norm_desc
            and r["frequency"] == period
            and r["type"] == tx_type
        ),
        None,
    )
    if existing is not None:
        pending_workflows.clear(conversation_id)
        due_text = _format_recurring_due_date(existing["next_due_date"])
        payload: dict[str, Any] = {
            "response": (
                f"{prefix_text}A {period} {tx_type} rule for {existing['description']} "
                f"already exists (next due {due_text})."
            ),
            "conversation_id": conversation_id,
        }
        if transactions_added:
            payload["transactions_added"] = transactions_added
        return payload

    pending_workflows.save(
        conversation_id,
        PendingWorkflow(
            kind="recurring_rule_confirm",
            original_message=original_message,
            month=month,
            slots={
                "description": description,
                "amount": amount,
                "type": tx_type,
                "category": category,
                "frequency": period,
                "start_date": start_date_str,
                "is_variable": is_variable,
            },
            missing_fields=["confirmation"],
        ),
    )

    due_label = _format_recurring_due_date(start_date_str)
    amount_text = format_amount(amount)
    if is_variable:
        prompt = (
            f"Add {description}, ~{amount_text} {period} ({tx_type}, estimate), "
            f"starting {due_label}? This is an estimate and will NOT be posted automatically — "
            "you log each bill yourself. Reply yes to add or no to cancel."
        )
    else:
        period_unit = {"weekly": "week", "monthly": "month", "yearly": "year"}[period]
        prompt = (
            f"Add {description}, {amount_text} {period} ({tx_type}), "
            f"starting {due_label}? It will be posted automatically each {period_unit}. "
            "Reply yes to add or no to cancel."
        )
        if date.fromisoformat(start_date_str) < today_d:
            prompt += " This will also add the past payments up to today."

    payload = {
        "response": f"{prefix_text}{prompt}",
        "pending_workflow": "recurring_rule_confirm",
        "conversation_id": conversation_id,
    }
    if transactions_added:
        payload["transactions_added"] = transactions_added
    return payload


def _advance_transaction_workflow(
    conversation_id: str,
    original_message: str,
    month: str | None,
    remaining_descriptions: list[dict[str, Any]],
    pending_duplicates: list[dict[str, Any]],
    has_saved: bool,
    prefix_text: str = "",
    transactions_added: int | None = None,
    pending_invalid_dates: list[dict[str, Any]] | None = None,
    pending_missing_amounts: list[dict[str, Any]] | None = None,
    pending_recurring: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    remaining_invalid_dates = list(pending_invalid_dates or [])
    remaining_missing_amounts = list(pending_missing_amounts or [])
    remaining_recurring = list(pending_recurring or [])
    if pending_duplicates:
        pending_workflows.save(
            conversation_id,
            PendingWorkflow(
                kind="transaction_duplicate",
                original_message=original_message,
                month=month,
                slots={
                    "transaction": pending_duplicates[0],
                    "remaining_transactions": remaining_descriptions,
                    "pending_duplicates": pending_duplicates[1:],
                    "pending_invalid_dates": remaining_invalid_dates,
                    "pending_missing_amounts": remaining_missing_amounts,
                    "pending_recurring": remaining_recurring,
                    "has_saved_transactions": has_saved,
                },
                missing_fields=["confirmation"],
            ),
        )
        payload: dict[str, Any] = {
            "response": f"{prefix_text}{duplicate_confirmation_question(pending_duplicates[0])}",
            "pending_workflow": "transaction_duplicate",
            "conversation_id": conversation_id,
        }
        if transactions_added:
            payload["transactions_added"] = transactions_added
        return payload

    if remaining_missing_amounts:
        pending_workflows.save(
            conversation_id,
            PendingWorkflow(
                kind="transaction_amount",
                original_message=original_message,
                month=month,
                slots={
                    "transaction": remaining_missing_amounts[0],
                    "remaining_transactions": remaining_descriptions,
                    "pending_duplicates": pending_duplicates,
                    "pending_invalid_dates": remaining_invalid_dates,
                    "pending_missing_amounts": remaining_missing_amounts[1:],
                    "pending_recurring": remaining_recurring,
                    "has_saved_transactions": has_saved,
                },
                missing_fields=["amount"],
            ),
        )
        payload = {
            "response": f"{prefix_text}{missing_amount_question(remaining_missing_amounts[0])}",
            "pending_workflow": "transaction_amount",
            "conversation_id": conversation_id,
        }
        if transactions_added:
            payload["transactions_added"] = transactions_added
        return payload

    if remaining_descriptions:
        pending_workflows.save(
            conversation_id,
            PendingWorkflow(
                kind="transaction_description",
                original_message=original_message,
                month=month,
                slots={
                    "transaction": remaining_descriptions[0],
                    "remaining_transactions": remaining_descriptions[1:],
                    "pending_duplicates": pending_duplicates,
                    "pending_invalid_dates": remaining_invalid_dates,
                    "pending_missing_amounts": remaining_missing_amounts,
                    "pending_recurring": remaining_recurring,
                    "has_saved_transactions": has_saved,
                },
                missing_fields=["description"],
            ),
        )
        payload = {
            "response": f"{prefix_text}{missing_description_question(remaining_descriptions[0])}",
            "awaiting_transaction_description": True,
            "pending_workflow": "transaction_description",
            "conversation_id": conversation_id,
        }
        if transactions_added:
            payload["transactions_added"] = transactions_added
        return payload

    if remaining_invalid_dates:
        pending_workflows.save(
            conversation_id,
            PendingWorkflow(
                kind="transaction_date",
                original_message=original_message,
                month=month,
                slots={
                    "transaction": remaining_invalid_dates[0],
                    "remaining_transactions": remaining_descriptions,
                    "pending_duplicates": pending_duplicates,
                    "pending_invalid_dates": remaining_invalid_dates[1:],
                    "pending_missing_amounts": remaining_missing_amounts,
                    "pending_recurring": list(pending_recurring or []),
                    "has_saved_transactions": has_saved,
                },
                missing_fields=["date"],
            ),
        )
        payload = {
            "response": f"{prefix_text}{invalid_date_question(remaining_invalid_dates[0])}",
            "pending_workflow": "transaction_date",
            "conversation_id": conversation_id,
        }
        if transactions_added:
            payload["transactions_added"] = transactions_added
        return payload

    remaining_recurring = list(pending_recurring or [])
    if remaining_recurring:
        return _start_recurring_rule_confirmation(
            remaining_recurring[0],
            original_message,
            month,
            conversation_id,
            prefix_text=prefix_text,
            transactions_added=transactions_added,
        )

    pending_workflows.clear(conversation_id)
    payload = {
        "response": prefix_text.strip(),
        "conversation_id": conversation_id,
    }
    if transactions_added:
        payload["transactions_added"] = transactions_added
    return payload


def _format_requested_context_lines(plan: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    if "budgets" in plan:
        budgets = plan["budgets"]
        summary = plan.get("budget_summary") or {}
        if budgets:
            budget_parts = [
                f"{b['category']}: {format_amount(b['spent'])} / {format_amount(b['budget'])} "
                f"({format_amount(b['remaining'])} remaining)"
                for b in budgets
            ]
            lines.append(
                f"Budgets ({format_amount(summary.get('total_spent', 0))} spent of "
                f"{format_amount(summary.get('total_budget', 0))}): " + "; ".join(budget_parts)
            )
        else:
            lines.append("Budgets: No budgets are set yet.")

    if "savings" in plan:
        lines.append(f"Recorded savings: {format_amount(plan['savings'])}.")

    if "income" in plan:
        lines.append(f"Recorded income: {format_amount(plan['income'])}.")

    if "goals" in plan:
        goals = plan["goals"]
        if goals:
            goal_parts = [
                f"{g['name']}: {format_amount(g['current'])} / {format_amount(g['target'])} "
                f"({g['progress']}%)"
                for g in goals
            ]
            lines.append("Goals: " + "; ".join(goal_parts))
        else:
            lines.append("Goals: No savings goals are set yet.")

    return lines


def affordability_fallback_response(plan: dict[str, Any]) -> str:
    item_label = f"the {plan['item']}" if plan.get("item") else "this purchase"
    verdict = "Yes, you can afford" if plan.get("affordable") else "No, you cannot afford"
    lines = [
        f"{verdict} {item_label} at {format_amount(plan['purchase_amount'])}. "
        f"Your current remaining balance is {format_amount(plan['current_remaining'])}, "
        f"which would leave {format_amount(plan['remaining_after_purchase'])} after the purchase."
    ]
    lines.extend(_format_requested_context_lines(plan))
    return " ".join(lines)


def what_if_fallback_response(plan: dict[str, Any]) -> str:
    lines = [
        f"Hypothetically spending {format_amount(plan['purchase_amount'])} would change your "
        f"remaining balance from {format_amount(plan['current_remaining'])} to "
        f"{format_amount(plan['remaining_after_purchase'])}."
    ]
    lines.extend(_format_requested_context_lines(plan))
    return " ".join(lines)


def execute_affordability_or_what_if(
    question_type: Literal["affordability", "what_if"],
    user_message: str,
    amount: float,
    month: str | None,
    conversation_id: str,
    *,
    item: str | None = None,
    requested_context: list[str] | None = None,
) -> dict[str, Any]:
    plan = calculate_plan(
        question_type,
        amount,
        month,
        item=item,
        requested_context=requested_context,
    )
    if plan.get("no_data"):
        return {
            "response": (
                "I don't have any financial data yet. "
                "Add some transactions, budgets, or savings goals "
                "and I'll be able to help you analyze your finances."
            ),
            "calculation": plan,
            "conversation_id": conversation_id,
        }

    advisor_started_at = time.perf_counter()
    try:
        response = advise(user_message, plan)
    except Exception as exc:
        _log_step_failure("advisor", exc, advisor_started_at)
        response = (
            affordability_fallback_response(plan)
            if question_type == "affordability"
            else what_if_fallback_response(plan)
        )

    return {
        "response": response,
        "calculation": plan,
        "conversation_id": conversation_id,
    }


def _price_clarification_response(amount: float | None, conversation_id: str) -> dict[str, Any]:
    amount_text = f" ({format_amount(amount)})" if amount else ""
    return {
        "response": (
            f"I saw the amount{amount_text}, but there is no active purchase check or pending "
            "transaction. If you want to check affordability, ask something like 'Can I afford a "
            "₹1,50,000 laptop?'. If you want to record a transaction, include what happened "
            "(for example, 'I spent ₹500 on food')."
        ),
        "conversation_id": conversation_id,
    }


_GOAL_NAME_DISALLOWED_WORDS_RE = re.compile(
    r"\b(?:save|spent|add|delete|update|set|want|contribute)\b",
    re.IGNORECASE,
)
_GOAL_NAME_ONLY_AMOUNT_RE = re.compile(
    r"^\s*(?:₹|rs\.?|inr|\$)?\s*[\d,]+(?:\.\d+)?(?:\s*(?:k|thousand|thousands|lakh|lakhs|lac|lacs|crore|crores|cr|million|millions|mn|billion|billions|bn|hundred|hundreds))?\s*(?:/-)?\s*$",
    re.IGNORECASE,
)
_GOAL_NAME_FILLER_WORDS = frozenset({
    "wait",
    "ok",
    "okay",
    "hmm",
    "sure",
    "fine",
    "yes",
    "nothing",
    "skip",
    "stop",
    "hi",
    "hello",
    "thanks",
})


def duplicate_goal_message(existing: dict[str, Any]) -> str:
    current_amount = existing.get("current") or 0
    target_amount = existing.get("target") or 0
    return (
        f"You already have a goal '{existing['name']}' "
        f"({format_amount(current_amount)} of {format_amount(target_amount)}). "
        "Reply with a different name, or 'cancel'."
    )


def duplicate_goal_choice_message(existing: dict[str, Any]) -> str:
    current_amount = existing.get("current") or 0
    target_amount = existing.get("target") or 0
    return (
        f"You already have a goal '{existing['name']}' "
        f"({format_amount(current_amount)} of {format_amount(target_amount)}). "
        "Reply 1 to add money to it, 2 to use a different name, or cancel."
    )


def contribute_to_goal(
    existing_goal: dict[str, Any],
    amount: float,
    conversation_id: str,
) -> dict[str, Any]:
    """Add a contribution to an existing goal and format the chat reply."""
    if amount <= 0:
        return {
            "response": "Contribution amount must be greater than zero.",
            "conversation_id": conversation_id,
        }

    updated_goal = update_goal_progress(
        existing_goal["id"],
        amount,
    )
    if not updated_goal:
        return {
            "response": (
                f"I couldn't find a goal named "
                f"'{existing_goal['name']}'. Please create the goal first."
            ),
            "conversation_id": conversation_id,
        }

    new_current = updated_goal["current"]
    target = updated_goal["target"]

    if target is not None and new_current > target:
        over_by = new_current - target
        return {
            "response": (
                f"₹{amount:,.0f} added to your "
                f"{updated_goal['name']} goal. "
                f"You have now saved ₹{new_current:,.0f} "
                f"out of ₹{target:,.0f} — your goal is now over target by ₹{over_by:,.0f}."
            ),
            "conversation_id": conversation_id,
        }

    return {
        "response": (
            f"₹{amount:,.0f} added to your "
            f"{updated_goal['name']} goal. "
            f"You have now saved ₹{new_current:,.0f} "
            f"out of ₹{target:,.0f}."
        ),
        "conversation_id": conversation_id,
    }


def save_goal_or_prompt_name(
    goal: dict[str, Any],
    original_message: str,
    month: str | None,
    conversation_id: str,
    *,
    show_choice_menu: bool = True,
) -> dict[str, Any]:
    cleaned_name = " ".join((goal.get("name") or "").strip().split())
    normalized_deadline, deadline_error = validate_goal_deadline(goal.get("deadline"))
    if deadline_error:
        pending_workflows.clear(conversation_id)
        return {
            "response": deadline_error,
            "conversation_id": conversation_id,
        }

    pending_goal = {
        "name": cleaned_name,
        "target": goal.get("target"),
        "current": goal.get("current") or 0,
        "deadline": normalized_deadline,
    }

    if len(cleaned_name) > 100:
        pending_workflows.save(
            conversation_id,
            PendingWorkflow(
                kind="goal_name",
                original_message=original_message,
                month=month,
                slots={"goal": pending_goal},
                missing_fields=["name"],
            ),
        )
        return {
            "response": (
                "Goal names must be 100 characters or fewer. "
                "Please reply with a shorter name, or 'cancel'."
            ),
            "pending_workflow": "goal_name",
            "conversation_id": conversation_id,
        }

    result = add_goal(
        cleaned_name,
        pending_goal["target"],
        pending_goal["current"],
        pending_goal["deadline"],
    )
    if not result["created"]:
        existing = result["existing"]
        if show_choice_menu:
            pending_workflows.save(
                conversation_id,
                PendingWorkflow(
                    kind="goal_name_choice",
                    original_message=original_message,
                    month=month,
                    slots={
                        "existing_goal_id": existing["id"],
                        "existing_goal_name": existing["name"],
                        "goal": pending_goal,
                    },
                    missing_fields=["choice"],
                ),
            )
            return {
                "response": duplicate_goal_choice_message(existing),
                "pending_workflow": "goal_name_choice",
                "conversation_id": conversation_id,
            }

        pending_workflows.save(
            conversation_id,
            PendingWorkflow(
                kind="goal_name",
                original_message=original_message,
                month=month,
                slots={"goal": pending_goal},
                missing_fields=["name"],
            ),
        )
        return {
            "response": duplicate_goal_message(existing),
            "pending_workflow": "goal_name",
            "conversation_id": conversation_id,
        }

    pending_workflows.clear(conversation_id)
    return {
        "response": goal_response(result["goal"]),
        "conversation_id": conversation_id,
    }


_DROPPABLE_AMOUNT_WORKFLOW_KINDS = frozenset({
    "transaction_amount",
    "affordability_amount",
    "what_if_amount",
    "budget_amount",
    "goal_target",
    "goal_contribution_amount",
})

_AMOUNT_NEW_REQUEST_START_RE = re.compile(
    r"^(?:how|what|when|why|which|can|could|should|would|show|tell|list)\b",
    re.IGNORECASE,
)

_DESCRIPTION_NEW_REQUEST_START_RE = re.compile(
    r"^(?:how|what|when|why|which|can|could|should|would|show|tell|list|"
    r"delete|update|set|add|remove)\b",
    re.IGNORECASE,
)

_STATEMENT_NEW_REQUEST_START_RE = re.compile(
    r"^i\s+(?:spent|paid|saved|want|bought|received|earned)\b",
    re.IGNORECASE,
)

_BARE_NUMBER_RE = re.compile(r"^[₹$+-]?\s*\d[\d,]*(?:\.\d+)?(?:\s*/-)?$")


def classify_pending_reply(
    workflow: PendingWorkflow,
    reply: str,
) -> Literal["answer", "new_request", "reask"]:
    """Classify a reply to an active pending workflow as answer, new_request, or reask."""
    cleaned = reply.strip()

    if workflow.kind in _DROPPABLE_AMOUNT_WORKFLOW_KINDS:
        if (
            "?" in cleaned
            or _AMOUNT_NEW_REQUEST_START_RE.match(cleaned)
            or _STATEMENT_NEW_REQUEST_START_RE.match(cleaned)
        ):
            return "new_request"
        if parse_money_amount(cleaned) is not None:
            return "answer"
        return "reask"

    if workflow.kind == "transaction_date":
        if not cleaned:
            return "reask"
        if (
            "?" in cleaned
            or _DESCRIPTION_NEW_REQUEST_START_RE.match(cleaned)
            or _STATEMENT_NEW_REQUEST_START_RE.match(cleaned)
        ):
            return "new_request"
        return "answer"

    if workflow.kind == "transaction_description":
        if not cleaned:
            return "reask"
        if (
            "?" in cleaned
            or _DESCRIPTION_NEW_REQUEST_START_RE.match(cleaned)
            or _STATEMENT_NEW_REQUEST_START_RE.match(cleaned)
            or is_price_or_bare_amount_message(cleaned)
            or _BARE_NUMBER_RE.match(cleaned)
        ):
            return "new_request"
        return "answer"

    return "answer"


def _format_unsaved_transaction_item(item: dict[str, Any]) -> str:
    amount = item.get("amount")
    description = (item.get("description") or "").strip()
    tx_type = (item.get("type") or "transaction").strip()
    if amount is None:
        return description or (item.get("category") or "").strip() or tx_type
    amount_text = format_amount(amount)
    if description:
        return f"{amount_text} {description}"
    return f"{amount_text} {tx_type}"


def build_dropped_workflow_notice(workflow: PendingWorkflow) -> str:
    """Build a short notice describing the pending workflow that was dropped."""
    if workflow.kind in {"transaction_amount", "transaction_date", "transaction_description", "transaction_duplicate"}:
        unsaved_items: list[dict[str, Any]] = []
        current_tx = workflow.slots.get("transaction")
        if isinstance(current_tx, dict):
            unsaved_items.append(current_tx)
        for item in workflow.slots.get("remaining_transactions") or []:
            if isinstance(item, dict):
                unsaved_items.append(item)
        for item in workflow.slots.get("pending_duplicates") or []:
            if isinstance(item, dict):
                unsaved_items.append(item)
        for item in workflow.slots.get("pending_invalid_dates") or []:
            if isinstance(item, dict):
                unsaved_items.append(item)
        for item in workflow.slots.get("pending_missing_amounts") or []:
            if isinstance(item, dict):
                unsaved_items.append(item)
        unsaved_text = ", ".join(
            _format_unsaved_transaction_item(item) for item in unsaved_items
        )
        if unsaved_text:
            return (
                f"I dropped the earlier question. Not saved: {unsaved_text}. "
                "Already saved items stay."
            )
        return "I dropped the earlier question. Already saved items stay."

    if workflow.kind == "affordability_amount":
        item = workflow.slots.get("item")
        if item:
            return f"I dropped the earlier affordability question for {item}."
        return "I dropped the earlier affordability question."

    if workflow.kind == "what_if_amount":
        return "I dropped the earlier what-if question."

    if workflow.kind == "budget_amount":
        category = workflow.slots.get("category")
        if category:
            return f"I dropped the earlier {category} budget question."
        return "I dropped the earlier budget question."

    if workflow.kind == "goal_target":
        goal_name = (workflow.slots.get("goal") or {}).get("name")
        if goal_name:
            return f"I dropped the earlier goal target question for {goal_name}."
        return "I dropped the earlier goal target question."

    if workflow.kind == "goal_contribution_amount":
        goal_name = workflow.slots.get("existing_goal_name")
        if goal_name:
            return f"I dropped the earlier contribution question for {goal_name}."
        return "I dropped the earlier goal contribution question."

    if workflow.kind == "recurring_rule_confirm":
        desc = (workflow.slots.get("description") or "").strip()
        if desc:
            return f"I dropped the earlier recurring payment confirmation for {desc}."
        return "I dropped the earlier recurring payment confirmation."

    return "I dropped the earlier question."


def handle_pending_workflow(
    workflow: PendingWorkflow,
    reply: str,
    conversation_id: str,
) -> dict[str, Any]:
    cleaned_reply = reply.strip()

    if is_cancel_message(cleaned_reply):
        pending_workflows.clear(conversation_id)
        if workflow.kind in {"transaction_amount", "transaction_date", "transaction_description", "transaction_duplicate"}:
            if workflow.slots.get("has_saved_transactions"):
                msg = (
                    "Okay, I dropped the remaining unsaved items. "
                    "The transactions that were already saved remain."
                )
            else:
                msg = "Okay, I did not record that transaction."
        elif workflow.kind == "delete_confirmation":
            msg = "Okay, I did not delete that transaction."
        elif workflow.kind == "goal_name_choice":
            msg = "Okay, I did not create or change any goal."
        elif workflow.kind == "recurring_rule_confirm":
            msg = "Okay, I did not add that recurring rule."
        else:
            msg = "Okay, I cancelled that request."
        return {
            "response": msg,
            "conversation_id": conversation_id,
        }

    if workflow.kind == "transaction_amount":
        transaction = dict(workflow.slots["transaction"])
        remaining_desc = list(workflow.slots.get("remaining_transactions") or [])
        pending_dups = list(workflow.slots.get("pending_duplicates") or [])
        remaining_invalid_dates = list(workflow.slots.get("pending_invalid_dates") or [])
        remaining_missing_amounts = list(workflow.slots.get("pending_missing_amounts") or [])
        remaining_recurring = list(workflow.slots.get("pending_recurring") or [])
        has_saved = bool(workflow.slots.get("has_saved_transactions"))

        amount = parse_money_amount(cleaned_reply)
        if amount is None:
            return {
                "response": f"{missing_amount_question(transaction)} For example: 250 or 1.5k.",
                "pending_workflow": "transaction_amount",
                "conversation_id": conversation_id,
            }

        transaction["amount"] = amount
        if transaction_needs_description(transaction):
            return _advance_transaction_workflow(
                conversation_id,
                workflow.original_message,
                workflow.month,
                [transaction, *remaining_desc],
                pending_dups,
                has_saved=has_saved,
                pending_invalid_dates=remaining_invalid_dates,
                pending_missing_amounts=remaining_missing_amounts,
                pending_recurring=remaining_recurring,
            )

        raw_date = transaction.get("date")
        if raw_date is not None and str(raw_date).strip() != "":
            normalized_date, date_error = validate_chat_transaction_date(raw_date)
            if date_error:
                return _advance_transaction_workflow(
                    conversation_id,
                    workflow.original_message,
                    workflow.month,
                    remaining_desc,
                    pending_dups,
                    has_saved=has_saved,
                    pending_invalid_dates=[transaction, *remaining_invalid_dates],
                    pending_missing_amounts=remaining_missing_amounts,
                    pending_recurring=remaining_recurring,
                )
            transaction["date"] = normalized_date

        if _is_recurring_rule_candidate(transaction):
            return _advance_transaction_workflow(
                conversation_id,
                workflow.original_message,
                workflow.month,
                remaining_desc,
                pending_dups,
                has_saved=has_saved,
                pending_invalid_dates=remaining_invalid_dates,
                pending_missing_amounts=remaining_missing_amounts,
                pending_recurring=[transaction, *remaining_recurring],
            )

        prepare_transaction(transaction)
        existing_keys = {_transaction_duplicate_key(t) for t in get_transactions()}
        if _transaction_duplicate_key(transaction) in existing_keys:
            return _advance_transaction_workflow(
                conversation_id,
                workflow.original_message,
                workflow.month,
                remaining_desc,
                [transaction, *pending_dups],
                has_saved=has_saved,
                pending_invalid_dates=remaining_invalid_dates,
                pending_missing_amounts=remaining_missing_amounts,
                pending_recurring=remaining_recurring,
            )

        add_transaction(transaction)
        return _advance_transaction_workflow(
            conversation_id,
            workflow.original_message,
            workflow.month,
            remaining_desc,
            pending_dups,
            has_saved=True,
            prefix_text=f"{transaction_response(transaction)} ",
            transactions_added=1,
            pending_invalid_dates=remaining_invalid_dates,
            pending_missing_amounts=remaining_missing_amounts,
            pending_recurring=remaining_recurring,
        )

    if workflow.kind == "transaction_date":
        transaction = dict(workflow.slots["transaction"])
        remaining_desc = list(workflow.slots.get("remaining_transactions") or [])
        pending_dups = list(workflow.slots.get("pending_duplicates") or [])
        remaining_invalid_dates = list(workflow.slots.get("pending_invalid_dates") or [])
        remaining_missing_amounts = list(workflow.slots.get("pending_missing_amounts") or [])
        remaining_recurring = list(workflow.slots.get("pending_recurring") or [])
        has_saved = bool(workflow.slots.get("has_saved_transactions"))

        normalized_date, date_error = validate_chat_transaction_date(cleaned_reply)
        if date_error:
            return {
                "response": date_error,
                "pending_workflow": "transaction_date",
                "conversation_id": conversation_id,
            }

        transaction["date"] = normalized_date
        if transaction_needs_description(transaction):
            return _advance_transaction_workflow(
                conversation_id,
                workflow.original_message,
                workflow.month,
                [transaction, *remaining_desc],
                pending_dups,
                has_saved=has_saved,
                pending_invalid_dates=remaining_invalid_dates,
                pending_missing_amounts=remaining_missing_amounts,
                pending_recurring=remaining_recurring,
            )

        if _is_recurring_rule_candidate(transaction):
            return _advance_transaction_workflow(
                conversation_id,
                workflow.original_message,
                workflow.month,
                remaining_desc,
                pending_dups,
                has_saved=has_saved,
                pending_invalid_dates=remaining_invalid_dates,
                pending_missing_amounts=remaining_missing_amounts,
                pending_recurring=[transaction, *remaining_recurring],
            )

        prepare_transaction(transaction)
        existing_keys = {_transaction_duplicate_key(t) for t in get_transactions()}
        if _transaction_duplicate_key(transaction) in existing_keys:
            return _advance_transaction_workflow(
                conversation_id,
                workflow.original_message,
                workflow.month,
                remaining_desc,
                [transaction, *pending_dups],
                has_saved=has_saved,
                pending_invalid_dates=remaining_invalid_dates,
                pending_missing_amounts=remaining_missing_amounts,
                pending_recurring=remaining_recurring,
            )

        add_transaction(transaction)
        return _advance_transaction_workflow(
            conversation_id,
            workflow.original_message,
            workflow.month,
            remaining_desc,
            pending_dups,
            has_saved=True,
            prefix_text=f"{transaction_response(transaction)} ",
            transactions_added=1,
            pending_invalid_dates=remaining_invalid_dates,
            pending_missing_amounts=remaining_missing_amounts,
            pending_recurring=remaining_recurring,
        )

    if workflow.kind == "transaction_duplicate":
        transaction = dict(workflow.slots["transaction"])
        remaining_desc = list(workflow.slots.get("remaining_transactions") or [])
        pending_dups = list(workflow.slots.get("pending_duplicates") or [])
        remaining_invalid_dates = list(workflow.slots.get("pending_invalid_dates") or [])
        remaining_missing_amounts = list(workflow.slots.get("pending_missing_amounts") or [])
        has_saved = bool(workflow.slots.get("has_saved_transactions"))
        normalized = cleaned_reply.rstrip(".!").strip().lower()

        if normalized == "yes":
            finalize_and_save_transaction(transaction)
            return _advance_transaction_workflow(
                conversation_id,
                workflow.original_message,
                workflow.month,
                remaining_desc,
                pending_dups,
                has_saved=True,
                prefix_text=f"{transaction_response(transaction)} ",
                transactions_added=1,
                pending_invalid_dates=remaining_invalid_dates,
                pending_missing_amounts=remaining_missing_amounts,
            )

        if normalized == "no":
            return _advance_transaction_workflow(
                conversation_id,
                workflow.original_message,
                workflow.month,
                remaining_desc,
                pending_dups,
                has_saved=has_saved,
                prefix_text="Skipped duplicate transaction. ",
                pending_invalid_dates=remaining_invalid_dates,
                pending_missing_amounts=remaining_missing_amounts,
            )

        return {
            "response": (
                "Please reply 'yes' to save, 'no' to skip, or 'cancel' to drop remaining items. "
                f"{duplicate_confirmation_question(transaction)}"
            ),
            "pending_workflow": workflow.kind,
            "conversation_id": conversation_id,
        }

    if workflow.kind == "transaction_description":
        transaction = dict(workflow.slots["transaction"])
        remaining = list(workflow.slots.get("remaining_transactions") or [])
        pending_dups = list(workflow.slots.get("pending_duplicates") or [])
        remaining_invalid_dates = list(workflow.slots.get("pending_invalid_dates") or [])
        remaining_missing_amounts = list(workflow.slots.get("pending_missing_amounts") or [])
        remaining_recurring = list(workflow.slots.get("pending_recurring") or [])
        has_saved = bool(workflow.slots.get("has_saved_transactions"))
        if not cleaned_reply:
            return {
                "response": missing_description_question(transaction),
                "awaiting_transaction_description": True,
                "pending_workflow": workflow.kind,
                "conversation_id": conversation_id,
            }

        transaction["description"] = cleaned_reply
        if _is_recurring_rule_candidate(transaction):
            return _advance_transaction_workflow(
                conversation_id,
                workflow.original_message,
                workflow.month,
                remaining,
                pending_dups,
                has_saved=has_saved,
                pending_invalid_dates=remaining_invalid_dates,
                pending_missing_amounts=remaining_missing_amounts,
                pending_recurring=[transaction, *remaining_recurring],
            )
        prepare_transaction(transaction)
        existing_keys = {_transaction_duplicate_key(t) for t in get_transactions()}
        if _transaction_duplicate_key(transaction) in existing_keys:
            pending_workflows.save(
                conversation_id,
                PendingWorkflow(
                    kind="transaction_duplicate",
                    original_message=workflow.original_message,
                    month=workflow.month,
                    slots={
                        "transaction": transaction,
                        "remaining_transactions": remaining,
                        "pending_duplicates": pending_dups,
                        "pending_invalid_dates": remaining_invalid_dates,
                        "pending_missing_amounts": remaining_missing_amounts,
                        "has_saved_transactions": has_saved,
                    },
                    missing_fields=["confirmation"],
                ),
            )
            return {
                "response": duplicate_confirmation_question(transaction),
                "pending_workflow": "transaction_duplicate",
                "conversation_id": conversation_id,
            }

        add_transaction(transaction)
        return _advance_transaction_workflow(
            conversation_id,
            workflow.original_message,
            workflow.month,
            remaining,
            pending_dups,
            has_saved=True,
            prefix_text=f"{transaction_response(transaction)} ",
            transactions_added=1,
            pending_invalid_dates=remaining_invalid_dates,
            pending_missing_amounts=remaining_missing_amounts,
        )

    if workflow.kind in {"affordability_amount", "what_if_amount"}:
        amount = parse_money_amount(cleaned_reply)
        if amount is None:
            return {
                "response": (
                    "Please provide a single valid positive amount "
                    "(for example: 150000, ₹1,50,000, or 1.5 lakh), "
                    "or say 'cancel' to start over."
                ),
                "pending_workflow": workflow.kind,
                "conversation_id": conversation_id,
            }

        pending_workflows.clear(conversation_id)
        item = workflow.slots.get("item") or extract_purchase_item(cleaned_reply)
        requested_context = list(
            dict.fromkeys([
                *(workflow.slots.get("requested_context") or []),
                *extract_requested_context(cleaned_reply),
            ])
        )
        question_type: Literal["affordability", "what_if"] = (
            "affordability" if workflow.kind == "affordability_amount" else "what_if"
        )
        item_clause = f"Item: {item}, " if item else ""
        effective_question = (
            f"{workflow.original_message} "
            f"({item_clause}Purchase amount: {format_amount(amount)})"
        )
        return execute_affordability_or_what_if(
            question_type,
            effective_question,
            amount,
            workflow.month,
            conversation_id,
            item=item,
            requested_context=requested_context,
        )

    if workflow.kind == "budget_amount":
        amount = parse_money_amount(cleaned_reply)
        if amount is None:
            return {
                "response": (
                    "Please provide a single valid positive budget amount, "
                    "or say 'cancel' to start over."
                ),
                "pending_workflow": workflow.kind,
                "conversation_id": conversation_id,
            }

        pending_workflows.clear(conversation_id)
        category = workflow.slots["category"]
        saved_budget = add_budget(category, amount)
        return {
            "response": budget_response(saved_budget),
            "conversation_id": conversation_id,
        }

    if workflow.kind == "goal_target":
        target = parse_money_amount(cleaned_reply)
        if target is None:
            return {
                "response": (
                    "Please provide a single valid positive target amount, "
                    "or say 'cancel' to start over."
                ),
                "pending_workflow": workflow.kind,
                "conversation_id": conversation_id,
            }

        goal = dict(workflow.slots["goal"])
        goal["target"] = target
        return save_goal_or_prompt_name(
            goal,
            workflow.original_message,
            workflow.month,
            conversation_id,
        )

    if workflow.kind == "goal_name_choice":
        existing_goal_id = workflow.slots.get("existing_goal_id")
        existing_goal_name = workflow.slots.get("existing_goal_name") or (
            (workflow.slots.get("goal") or {}).get("name") or "this goal"
        )
        normalized_choice = cleaned_reply.rstrip(string.punctuation).strip().lower()
        if normalized_choice == "no":
            pending_workflows.clear(conversation_id)
            return {
                "response": "Okay, I did not create or change any goal.",
                "conversation_id": conversation_id,
            }
        if normalized_choice == "1":
            existing_goal = (
                get_goal_by_id(existing_goal_id)
                if existing_goal_id is not None
                else None
            )
            if not existing_goal:
                pending_workflows.clear(conversation_id)
                return {
                    "response": (
                        f"I couldn't find the '{existing_goal_name}' goal anymore. "
                        "No new goal was created."
                    ),
                    "conversation_id": conversation_id,
                }
            pending_workflows.save(
                conversation_id,
                PendingWorkflow(
                    kind="goal_contribution_amount",
                    original_message=workflow.original_message,
                    month=workflow.month,
                    slots={
                        "existing_goal_id": existing_goal["id"],
                        "existing_goal_name": existing_goal["name"],
                    },
                    missing_fields=["amount"],
                ),
            )
            return {
                "response": (
                    f"How much do you want to add to '{existing_goal['name']}'? "
                    "No new goal will be created."
                ),
                "pending_workflow": "goal_contribution_amount",
                "conversation_id": conversation_id,
            }
        if normalized_choice == "2":
            pending_goal = dict(workflow.slots["goal"])
            pending_workflows.save(
                conversation_id,
                PendingWorkflow(
                    kind="goal_name",
                    original_message=workflow.original_message,
                    month=workflow.month,
                    slots={"goal": pending_goal},
                    missing_fields=["name"],
                ),
            )
            return {
                "response": "What should the new goal be called? Reply with a short name, or 'cancel'.",
                "pending_workflow": "goal_name",
                "conversation_id": conversation_id,
            }
        return {
            "response": (
                f"Reply 1 to add money to '{existing_goal_name}', "
                "2 to use a different name, or cancel."
            ),
            "pending_workflow": "goal_name_choice",
            "conversation_id": conversation_id,
        }

    if workflow.kind == "goal_contribution_amount":
        existing_goal_id = workflow.slots.get("existing_goal_id")
        existing_goal_name = workflow.slots.get("existing_goal_name") or "this goal"
        amount = parse_money_amount(cleaned_reply)
        if amount is None:
            return {
                "response": (
                    f"Please provide a valid positive amount to add to '{existing_goal_name}', "
                    "or say 'cancel' to start over."
                ),
                "pending_workflow": workflow.kind,
                "conversation_id": conversation_id,
            }
        existing_goal = (
            get_goal_by_id(existing_goal_id)
            if existing_goal_id is not None
            else None
        )
        if not existing_goal:
            pending_workflows.clear(conversation_id)
            return {
                "response": (
                    f"I couldn't find the '{existing_goal_name}' goal anymore. "
                    "No new goal was created."
                ),
                "conversation_id": conversation_id,
            }
        pending_workflows.clear(conversation_id)
        return contribute_to_goal(existing_goal, amount, conversation_id)

    if workflow.kind == "goal_name":
        if cleaned_reply.rstrip(".!").strip().lower() == "no":
            pending_workflows.clear(conversation_id)
            return {
                "response": "Okay, I did not create that goal.",
                "conversation_id": conversation_id,
            }

        candidate_name = " ".join(cleaned_reply.split())
        if not candidate_name:
            return {
                "response": "Please provide a non-empty goal name, or reply 'cancel'.",
                "pending_workflow": workflow.kind,
                "conversation_id": conversation_id,
            }

        if len(candidate_name) > 100:
            return {
                "response": (
                    "Goal names must be 100 characters or fewer. "
                    "Please reply with a shorter name, or 'cancel'."
                ),
                "pending_workflow": workflow.kind,
                "conversation_id": conversation_id,
            }

        normalized_filler = candidate_name.rstrip(string.punctuation).strip().lower()
        if (
            normalized_filler in _GOAL_NAME_FILLER_WORDS
            or _GOAL_NAME_DISALLOWED_WORDS_RE.search(candidate_name)
            or "?" in candidate_name
            or _GOAL_NAME_ONLY_AMOUNT_RE.match(candidate_name)
        ):
            return {
                "response": (
                    "That doesn't look like a goal name. "
                    "Reply with a short name like 'bike fund', or 'cancel' to drop this goal."
                ),
                "pending_workflow": workflow.kind,
                "conversation_id": conversation_id,
            }

        goal = dict(workflow.slots["goal"])
        pending_goal = {
            "name": candidate_name,
            "target": goal.get("target"),
            "current": goal.get("current") or 0,
            "deadline": goal.get("deadline"),
        }
        existing = find_goal_by_name(candidate_name)
        if existing is not None:
            pending_workflows.save(
                conversation_id,
                PendingWorkflow(
                    kind="goal_name",
                    original_message=workflow.original_message,
                    month=workflow.month,
                    slots={"goal": pending_goal},
                    missing_fields=["name"],
                ),
            )
            return {
                "response": duplicate_goal_message(existing),
                "pending_workflow": "goal_name",
                "conversation_id": conversation_id,
            }

        pending_workflows.save(
            conversation_id,
            PendingWorkflow(
                kind="goal_name_confirmation",
                original_message=workflow.original_message,
                month=workflow.month,
                slots={"goal": pending_goal},
                missing_fields=[],
            ),
        )
        target = pending_goal.get("target")
        if target is not None:
            confirm_msg = (
                f"Save the goal as '{candidate_name}' with a target of "
                f"{format_amount(target)}? Reply yes to save, or no to cancel."
            )
        else:
            confirm_msg = (
                f"Save the goal as '{candidate_name}'? Reply yes to save, or no to cancel."
            )
        return {
            "response": confirm_msg,
            "pending_workflow": "goal_name_confirmation",
            "conversation_id": conversation_id,
        }

    if workflow.kind == "goal_name_confirmation":
        normalized = cleaned_reply.rstrip(".!").strip().lower()
        if normalized == "yes":
            goal = dict(workflow.slots["goal"])
            return save_goal_or_prompt_name(
                goal,
                workflow.original_message,
                workflow.month,
                conversation_id,
                show_choice_menu=False,
            )
        if normalized == "no":
            pending_workflows.clear(conversation_id)
            return {
                "response": "Okay, I did not create that goal.",
                "conversation_id": conversation_id,
            }
        return {
            "response": "Reply yes to save, or no to cancel.",
            "pending_workflow": workflow.kind,
            "conversation_id": conversation_id,
        }

    if workflow.kind == "recurring_rule_confirm":
        normalized = cleaned_reply.rstrip(".!").strip().lower()
        if normalized in {"yes", "y"}:
            pending_workflows.clear(conversation_id)
            slots = workflow.slots
            try:
                rule_id = add_recurring_rule(
                    description=slots["description"],
                    amount=slots["amount"],
                    type=slots["type"],
                    category=slots.get("category"),
                    frequency=slots["frequency"],
                    start_date=slots["start_date"],
                    is_variable=bool(slots.get("is_variable")),
                )
            except DuplicateRecurringRule as err:
                return {
                    "response": str(err),
                    "conversation_id": conversation_id,
                }
            except ValueError as err:
                return {
                    "response": f"Could not add recurring rule: {err}",
                    "conversation_id": conversation_id,
                }

            if slots.get("is_variable"):
                rule = get_recurring_rule(rule_id)
                due_text = (
                    _format_recurring_due_date(rule["next_due_date"])
                    if rule
                    else _format_recurring_due_date(slots["start_date"])
                )
                return {
                    "response": (
                        f"Added variable recurring {slots['type']} rule: {slots['description']} "
                        f"(estimated {format_amount(slots['amount'])} {slots['frequency']}). "
                        f"Next due {due_text}. No transactions were posted automatically."
                    ),
                    "conversation_id": conversation_id,
                }

            posted_count = ensure_recurring_posted()
            rule = get_recurring_rule(rule_id)
            due_text = (
                _format_recurring_due_date(rule["next_due_date"])
                if rule
                else _format_recurring_due_date(slots["start_date"])
            )
            payment_word = "payment" if posted_count == 1 else "payments"
            return {
                "response": (
                    f"Added recurring {slots['type']} rule: {slots['description']} "
                    f"({format_amount(slots['amount'])} {slots['frequency']}). "
                    f"Posted {posted_count} {payment_word} now. Next due {due_text}."
                ),
                "conversation_id": conversation_id,
            }

        if normalized in {"no", "n"}:
            pending_workflows.clear(conversation_id)
            return {
                "response": "Okay, I did not add that recurring rule.",
                "conversation_id": conversation_id,
            }

        return {
            "response": "Please reply 'yes' to add the recurring rule, or 'no' to cancel.",
            "pending_workflow": workflow.kind,
            "conversation_id": conversation_id,
        }

    if workflow.kind == "delete_confirmation":
        normalized = cleaned_reply.rstrip(".!").lower()
        if normalized in {"yes", "y", "confirm", "delete", "delete it", "ok", "okay", "sure", "proceed"}:
            pending_workflows.clear(conversation_id)
            transaction_id = workflow.slots["transaction_id"]
            if not delete_transaction(transaction_id):
                return {
                    "response": f"Transaction #{transaction_id} was not found.",
                    "conversation_id": conversation_id,
                }
            return {
                "response": delete_response(),
                "conversation_id": conversation_id,
            }
        if normalized in {"no", "n", "stop", "don't", "do not", "keep", "keep it"}:
            pending_workflows.clear(conversation_id)
            return {
                "response": "Okay, I did not delete that transaction.",
                "conversation_id": conversation_id,
            }
        return {
            "response": "Please reply 'yes' to confirm deleting the transaction, or 'cancel' to keep it.",
            "pending_workflow": workflow.kind,
            "conversation_id": conversation_id,
        }

    pending_workflows.clear(conversation_id)
    return {
        "response": "I cleared that pending request. Please try asking again.",
        "conversation_id": conversation_id,
    }
    
def advise(message, plan):

    advisor = create_advisor(llm)

    task = create_advisor_task(
        advisor,
        message,
        plan
    )

    crew = Crew(
        agents=[advisor],
        tasks=[task],
        process=Process.sequential,
        verbose=False
    )

    return str(crew.kickoff())

def handle_plan_response(message, plan, conversation_id=None):
    if plan.get("no_data"):
        payload = {
            "response": (
                "I don't have any financial data yet. "
                "Add some transactions, budgets, or savings goals "
                "and I'll be able to help you analyze your finances."
            ),
            "plan": plan
        }
        if conversation_id:
            payload["conversation_id"] = conversation_id
        return payload

    advisor_started_at = time.perf_counter()
    try:
        response = advise(message, plan)
    except Exception as exc:
        _log_step_failure("advisor", exc, advisor_started_at)
        response = (
            "Your financial figures have been calculated, but I couldn't "
            "generate an explanation right now. Please try again shortly."
        )

    payload = {
        "response": response,
        "plan": plan
    }
    if conversation_id:
        payload["conversation_id"] = conversation_id
    return payload

@app.get("/summary")
def summary(month: str = None):
    _safe_ensure_recurring_posted()
    return get_financial_summary(month)

@app.get("/transactions")
def transactions():
    _safe_ensure_recurring_posted()
    return get_transactions()

@app.get("/available-months")
def available_months():
    _safe_ensure_recurring_posted()
    return get_available_months()

@app.delete("/transactions/{transaction_id}")
def delete_transaction_api(transaction_id: int):
    if not delete_transaction(transaction_id):
        raise HTTPException(status_code=404, detail="Transaction not found.")

    return {
        "response": "Transaction deleted successfully."
    }
@app.delete("/goals/{goal_id}")
def delete_goal_api(goal_id: int):
    if not delete_goal(goal_id):
        raise HTTPException(status_code=404, detail="Goal not found.")

    return {
        "response": "Goal deleted successfully."
    }

@app.put("/transactions/{transaction_id}")
def update_transaction_api(transaction_id: int, data: TransactionUpdatePayload):
    try:
        updated = update_transaction(
            transaction_id,
            data.model_dump(exclude_unset=True)
        )
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error

    if not updated:
        raise HTTPException(status_code=404, detail="Transaction not found.")

    return {
        "response": "Transaction updated successfully."
    }

@app.get("/budgets")
def budgets():
    _safe_ensure_recurring_posted()
    return get_budgets()

@app.get("/goals")
def goals():
    return get_goals()


@app.get("/recurring")
def recurring_overview():
    _safe_ensure_recurring_posted()
    return get_recurring_overview()


@app.post("/recurring", status_code=201)
def create_recurring_rule_api(data: RecurringRuleCreatePayload):
    start_date = data.start_date if data.start_date is not None else recurring_db.today_ist()
    try:
        rule_id = add_recurring_rule(
            description=data.description,
            amount=data.amount,
            type=data.type,
            category=data.category,
            frequency=data.frequency,
            start_date=start_date,
            end_date=data.end_date,
            is_variable=data.is_variable,
        )
    except DuplicateRecurringRule as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error

    _safe_ensure_recurring_posted()
    return get_recurring_rule(rule_id)


@app.patch("/recurring/{rule_id}")
def update_recurring_rule_api(rule_id: int, data: RecurringRuleUpdatePayload):
    try:
        updated = update_recurring_rule(
            rule_id,
            amount=data.amount,
            category=data.category,
            end_date=data.end_date,
        )
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error

    if not updated:
        raise HTTPException(status_code=404, detail="Recurring rule not found.")

    return get_recurring_rule(rule_id)


@app.post("/recurring/{rule_id}/pause")
def pause_recurring_rule_api(rule_id: int):
    try:
        updated = pause_recurring_rule(rule_id)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error

    if not updated:
        raise HTTPException(status_code=404, detail="Recurring rule not found.")

    return get_recurring_rule(rule_id)


@app.post("/recurring/{rule_id}/resume")
def resume_recurring_rule_api(rule_id: int):
    try:
        updated = resume_recurring_rule(rule_id)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error

    if not updated:
        raise HTTPException(status_code=404, detail="Recurring rule not found.")

    return get_recurring_rule(rule_id)


@app.post("/recurring/{rule_id}/end")
def end_recurring_rule_api(rule_id: int):
    try:
        updated = end_recurring_rule(rule_id)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error

    if not updated:
        raise HTTPException(status_code=404, detail="Recurring rule not found.")

    return get_recurring_rule(rule_id)


@app.delete("/recurring/{rule_id}")
def delete_recurring_rule_api(rule_id: int):
    if not delete_recurring_rule(rule_id):
        raise HTTPException(status_code=404, detail="Recurring rule not found.")

    return {"response": "Recurring rule deleted successfully."}

@app.post("/preview-csv")
async def preview_csv_api(file: UploadFile = File(...)):

    if not file.filename.lower().endswith(".csv"):
        raise HTTPException(
            status_code=400,
            detail="Please upload a CSV file.",
        )

    contents = await file.read()

    with tempfile.NamedTemporaryFile(
        delete=False,
        suffix=".csv"
    ) as temp:

        temp.write(contents)
        temp_path = temp.name

    try:
        result = preview_csv(temp_path)
        return result

    finally:
        os.remove(temp_path)


@app.post("/quick-analysis/preview")
async def quick_analysis_preview_api(
    file: UploadFile = File(...),
    amount_direction: str = Form("auto")
):
    """Read a statement for review without adding anything to SQLite."""
    if not file.filename.lower().endswith(".csv"):
        raise HTTPException(
            status_code=400,
            detail="Quick Analysis currently supports CSV files only.",
        )

    contents = await file.read()

    with tempfile.NamedTemporaryFile(
        delete=False,
        suffix=".csv"
    ) as temp:
        temp.write(contents)
        temp_path = temp.name

    try:
        result = preview_csv(
            temp_path,
            amount_direction=amount_direction,
            quick_analysis=True,
        )
        result["analysis_transactions"] = (
            result["transactions"] + result["duplicate_transactions"]
        )
        result["validation"] = inspect_csv(temp_path)
        result["amount_direction"] = amount_direction
        result["read_only"] = True
        return result
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    finally:
        os.remove(temp_path)


@app.post("/quick-analysis/report")
def quick_analysis_report(payload: dict):
    transactions = payload.get("transactions", [])

    if not isinstance(transactions, list) or not transactions:
        raise HTTPException(
            status_code=400,
            detail="Upload a statement with at least one readable transaction first.",
        )

    return build_quick_report(transactions)


@app.post("/quick-analysis/insights")
def quick_analysis_insights(payload: dict):
    report = payload.get("report")

    if not isinstance(report, dict) or not report.get("transaction_count"):
        raise HTTPException(
            status_code=400,
            detail="Generate a statement report before requesting insights.",
        )

    prompt = (
        "Review this uploaded bank-statement report. Give 3-4 concise, useful "
        "insights about cash flow, the largest spending area, and recurring costs "
        "only when the calculated data supports them. State that this is based on "
        "the uploaded statement and has not been imported."
    )

    advisor_started_at = time.perf_counter()
    try:
        return {
            "insights": advise(prompt, report),
            "source": "advisor"
        }
    except Exception as exc:
        _log_step_failure("quick_analysis_insights_advisor", exc, advisor_started_at)
        return {
            "insights": build_fallback_insights(report),
            "source": "local_fallback"
        }


def statement_question_amount(message):
    match = re.search(r"(?:₹|rs\.?\s*)?\s*([\d,]+(?:\.\d+)?)", message, re.IGNORECASE)

    if not match:
        return None

    try:
        return float(match.group(1).replace(",", ""))
    except ValueError:
        return None


def statement_goal_details(message):
    months_match = re.search(r"(\d+)\s*months?", message, re.IGNORECASE)
    if not months_match:
        return None

    target = None
    lakh_match = re.search(r"(?:₹|rs\.?\s*)?([\d,.]+)\s*lakh", message, re.IGNORECASE)
    crore_match = re.search(r"(?:₹|rs\.?\s*)?([\d,.]+)\s*crore", message, re.IGNORECASE)

    try:
        if crore_match:
            target = float(crore_match.group(1).replace(",", "")) * 10_000_000
        elif lakh_match:
            target = float(lakh_match.group(1).replace(",", "")) * 100_000
        else:
            amounts = [
                float(value.replace(",", ""))
                for value in re.findall(
                    r"(?:₹|rs\.?\s*)?\s*(\d[\d,]*(?:\.\d+)?)",
                    message,
                    re.IGNORECASE
                )
            ]
            target = max(amounts) if amounts else None
    except ValueError:
        return None

    months = int(months_match.group(1))
    if not target or months <= 0:
        return None

    return {"target": target, "months": months}


def statement_format_amount(amount):
    sign = "-" if amount < 0 else ""
    number = f"{abs(amount):.0f}"

    if len(number) <= 3:
        return f"{sign}₹{number}"

    last_three = number[-3:]
    remaining = number[:-3]
    groups = []
    while remaining:
        groups.append(remaining[-2:])
        remaining = remaining[:-2]

    return f"{sign}₹{','.join(reversed(groups))},{last_three}"


def build_statement_goal_plan(report, goal):
    periods = max(1, len(report.get("monthly_breakdown", [])))
    current_balance = report["available_balance"]
    remaining_target = max(goal["target"] - max(current_balance, 0), 0)
    required_monthly_saving = remaining_target / goal["months"]
    average_monthly_surplus = current_balance / periods
    monthly_gap = max(required_monthly_saving - average_monthly_surplus, 0)
    months_at_current_rate = (
        math.ceil(remaining_target / average_monthly_surplus)
        if average_monthly_surplus > 0 else None
    )

    return {
        "statement_goal_target": goal["target"],
        "statement_goal_months": goal["months"],
        "statement_goal_remaining": remaining_target,
        "current_statement_balance": current_balance,
        "required_monthly_saving": required_monthly_saving,
        "average_monthly_surplus": average_monthly_surplus,
        "monthly_gap": monthly_gap,
        "months_at_current_rate": months_at_current_rate,
        "feasible": average_monthly_surplus >= required_monthly_saving,
    }


def statement_goal_fallback(plan):
    feasibility = "is feasible" if plan["feasible"] else "is not feasible"
    timeline = (
        f" At the current rate, it would take roughly {plan['months_at_current_rate']} months."
        if plan["months_at_current_rate"] else " The statement does not show a positive monthly surplus to fund it."
    )

    return (
        f"Based on this uploaded statement, a {statement_format_amount(plan['statement_goal_target'])} "
        f"goal in {plan['statement_goal_months']} months {feasibility}. After the "
        f"calculated statement balance of {statement_format_amount(plan['current_statement_balance'])}, "
        f"you would need to set aside {statement_format_amount(plan['required_monthly_saving'])} per month. "
        f"Your average monthly surplus is {statement_format_amount(plan['average_monthly_surplus'])}, "
        f"leaving a monthly gap of {statement_format_amount(plan['monthly_gap'])}.{timeline}\n\n"
        "Practical options:\n"
        "- Extend the purchase timeline to match a sustainable monthly saving amount.\n"
        "- Reduce the target price or build a smaller initial payment first.\n"
        "- Close the monthly gap through verified extra income or lower discretionary spending before committing.\n"
        "- If considering financing, separately check the total borrowing cost and monthly repayment against your cash flow."
    )


def statement_purchase_months(message):
    if "next month" in message.lower():
        return 1

    match = re.search(r"(?:in|within|after)\s+(\d+)\s*months?", message, re.IGNORECASE)
    return int(match.group(1)) if match else 0


def build_statement_purchase_plan(report, amount, months):
    periods = max(1, len(report.get("monthly_breakdown", [])))
    monthly_surplus = report["available_balance"] / periods
    projected_balance = report["available_balance"] + (monthly_surplus * months)
    shortfall = max(amount - projected_balance, 0)
    additional_months_needed = (
        math.ceil(shortfall / monthly_surplus)
        if shortfall > 0 and monthly_surplus > 0 else 0
    )

    return {
        "statement_purchase_amount": amount,
        "statement_purchase_months": months,
        "current_statement_balance": report["available_balance"],
        "average_monthly_surplus": monthly_surplus,
        "projected_balance": projected_balance,
        "purchase_shortfall": shortfall,
        "additional_months_needed": additional_months_needed,
        "feasible": projected_balance >= amount,
    }


def statement_purchase_fallback(plan):
    timeframe = (
        f"in {plan['statement_purchase_months']} month(s)"
        if plan["statement_purchase_months"] else "at present"
    )

    if plan["feasible"]:
        return (
            f"Based on this uploaded statement, the {statement_format_amount(plan['statement_purchase_amount'])} "
            f"purchase is feasible {timeframe}. Your projected "
            f"balance is {statement_format_amount(plan['projected_balance'])}, using the current "
            f"average monthly surplus of {statement_format_amount(plan['average_monthly_surplus'])}."
        )

    delay = (
        f" Postponing it by about {plan['additional_months_needed']} additional month(s) at the same saving rate could close the gap."
        if plan["additional_months_needed"] else ""
    )
    return (
        f"Based on this uploaded statement, the {statement_format_amount(plan['statement_purchase_amount'])} "
        f"purchase is not feasible {timeframe}. Your projected "
        f"balance by then is {statement_format_amount(plan['projected_balance'])}, leaving a shortfall "
        f"of {statement_format_amount(plan['purchase_shortfall'])}.{delay}\n\n"
        "Practical options:\n"
        "- Delay the purchase until the projected balance covers the cost.\n"
        "- Consider a lower-priced configuration or reduce the purchase target.\n"
        "- Increase the planned monthly surplus through verified extra income or lower discretionary spending."
    )


def statement_question_fallback(intent, amount, report):
    balance = report["available_balance"]

    if intent in {"affordability", "what_if"} and amount is not None:
        after_purchase = balance - amount
        if intent == "affordability":
            status = "within" if after_purchase >= 0 else "above"
            return (
                "Based on this uploaded statement, your calculated available "
                f"balance is {format_amount(balance)}. A {format_amount(amount)} "
                f"purchase would leave {format_amount(after_purchase)}, so it is "
                f"{status} this statement's available balance."
            )

        return (
            "Based on this uploaded statement, spending "
            f"{format_amount(amount)} would change the calculated available balance "
            f"from {format_amount(balance)} to {format_amount(after_purchase)}."
        )

    return (
        "Based on this uploaded statement, the calculated available balance is "
        f"{format_amount(balance)}, with {format_amount(report['expenses'])} "
        "in recorded expenses."
    )


@app.post("/quick-analysis/question")
def quick_analysis_question(payload: dict):
    question = str(payload.get("question", "")).strip()
    report = payload.get("report")

    if not question:
        raise HTTPException(
            status_code=400,
            detail="Enter a question about this statement.",
        )

    if not isinstance(report, dict) or not report.get("transaction_count"):
        raise HTTPException(
            status_code=400,
            detail="Generate a statement report before asking a question.",
        )

    goal = statement_goal_details(question)
    if goal:
        plan = dict(report)
        goal_plan = build_statement_goal_plan(report, goal)
        plan.update(goal_plan)
        plan["analysis_scope"] = "uploaded statement only; these transactions are not imported"

        goal_advisor_started_at = time.perf_counter()
        try:
            response = advise(
                f"{question}\n\nCreate a practical feasibility plan using the calculated statement goal data.",
                plan
            )
            source = "advisor"
        except Exception as exc:
            _log_step_failure("quick_analysis_goal_advisor", exc, goal_advisor_started_at)
            response = statement_goal_fallback(goal_plan)
            source = "local_fallback"

        return {"response": response, "source": source, "goal_plan": goal_plan}

    purchase_amount = statement_question_amount(question)
    purchase_months = statement_purchase_months(question)
    if "afford" in question.lower() and purchase_amount:
        plan = dict(report)
        purchase_plan = build_statement_purchase_plan(
            report,
            purchase_amount,
            purchase_months
        )
        plan.update(purchase_plan)
        plan["analysis_scope"] = "uploaded statement only; these transactions are not imported"

        purchase_advisor_started_at = time.perf_counter()
        try:
            response = advise(
                f"{question}\n\nCreate a practical purchase-feasibility answer using the calculated statement data.",
                plan
            )
            source = "advisor"
        except Exception as exc:
            _log_step_failure("quick_analysis_purchase_advisor", exc, purchase_advisor_started_at)
            response = statement_purchase_fallback(purchase_plan)
            source = "local_fallback"

        return {
            "response": response,
            "source": source,
            "purchase_plan": purchase_plan
        }

    intent = "analyze"
    amount = None

    qa_analyzer_started_at = time.perf_counter()
    try:
        analysis = parse_agent_json(run_analyzer(question, llm))
        intent = analysis.get("intent", intent)
        amount = analysis.get("amount")
    except Exception as exc:
        _log_step_failure("quick_analysis_analyzer", exc, qa_analyzer_started_at)
        lower_question = question.lower()
        if "afford" in lower_question:
            intent = "affordability"
        elif "what happens" in lower_question or "if i spend" in lower_question:
            intent = "what_if"

    if intent in {"affordability", "what_if"} and amount is None:
        amount = statement_question_amount(question)

    if intent in {"affordability", "what_if"} and amount is None:
        raise HTTPException(
            status_code=400,
            detail="Please include the purchase amount in your question.",
        )

    plan = dict(report)
    plan["analysis_scope"] = "uploaded statement only; these transactions are not imported"

    if intent in {"affordability", "what_if"}:
        plan.update({
            "purchase_amount": amount,
            "remaining": report["available_balance"],
            "remaining_after_purchase": report["available_balance"] - amount,
            "affordable": report["available_balance"] >= amount,
        })

    qa_advisor_started_at = time.perf_counter()
    try:
        response = advise(
            f"{question}\n\nAnswer only from this uploaded statement. It has not been imported.",
            plan
        )
        source = "advisor"
    except Exception as exc:
        _log_step_failure("quick_analysis_advisor", exc, qa_advisor_started_at)
        response = statement_question_fallback(intent, amount, report)
        source = "local_fallback"

    return {"response": response, "source": source}


@app.post("/quick-analysis/import")
def quick_analysis_import(payload: dict):
    transactions = payload.get("transactions", [])

    if not isinstance(transactions, list) or not transactions:
        raise HTTPException(
            status_code=400,
            detail="There are no new statement transactions to import.",
        )

    existing = get_transactions()
    imported = 0
    duplicates = 0
    skipped_invalid_date = 0

    for transaction in transactions:
        try:
            amount = abs(float(transaction.get("amount", 0)))
        except (TypeError, ValueError):
            continue

        transaction_type = transaction.get("type")
        if amount == 0 or transaction_type not in {
            "income", "expense", "saving", "refund", "transfer"
        }:
            continue

        raw_date = transaction.get("date")
        if raw_date is not None and str(raw_date).strip() != "":
            parsed_date = normalize_date(raw_date)
            if not parsed_date or date.fromisoformat(parsed_date) > today_ist():
                skipped_invalid_date += 1
                continue
            tx_date = parsed_date
        else:
            tx_date = None

        normalized = {
            "description": str(transaction.get("description") or "Unlabelled transaction"),
            "amount": amount,
            "type": transaction_type,
            "category": str(transaction.get("category") or "Other"),
            "frequency": transaction.get("frequency") or "one_time",
            "date": tx_date,
            "total_amount": transaction.get("total_amount"),
            "installment_amount": transaction.get("installment_amount"),
            "installments_total": transaction.get("installments_total"),
            "installments_paid": transaction.get("installments_paid", 0),
        }

        if is_duplicate(normalized, existing):
            duplicates += 1
            continue

        add_transaction(normalized)
        existing.append(normalized)
        imported += 1

    return {
        "imported": imported,
        "duplicates": duplicates,
        "skipped_invalid_date": skipped_invalid_date,
    }

@app.post("/import-csv")
async def import_csv_api(file: UploadFile = File(...)):

    if not file.filename.lower().endswith(".csv"):
        raise HTTPException(
            status_code=400,
            detail="Please upload a CSV file.",
        )

    contents = await file.read()

    with tempfile.NamedTemporaryFile(
        delete=False,
        suffix=".csv"
    ) as temp:

        temp.write(contents)
        temp_path = temp.name

    try:
        result = import_csv(temp_path)  
        return result

    finally:
        os.remove(temp_path)

@app.post("/reset")
def reset():
    reset_all_data()
    pending_workflows.clear_all()

    return {
        "response": "All financial data has been reset."
    }


@app.get("/conversations")
def get_conversations(limit: int = Query(default=50, ge=1, le=200)):
    return list_conversations(limit=limit)


@app.get("/conversations/{conversation_id}")
def get_conversation(conversation_id: str):
    detail = get_conversation_detail(conversation_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    workflow = pending_workflows.get(conversation_id)
    detail["pending_workflow"] = workflow.kind if workflow is not None else None
    return detail


@app.delete("/conversations/{conversation_id}")
def delete_conversation_api(conversation_id: str):
    if not delete_conversation(conversation_id):
        raise HTTPException(status_code=404, detail="Conversation not found.")
    pending_workflows.clear(conversation_id)
    return {
        "response": "Conversation deleted successfully."
    }


@app.post("/chat")
def chat(request: ChatRequest):
    _safe_ensure_recurring_posted()
    conversation_id = request.conversation_id or str(uuid4())
    active_workflow = pending_workflows.get(conversation_id)

    if active_workflow is not None:
        if (
            not is_cancel_message(request.message)
            and classify_pending_reply(active_workflow, request.message) == "new_request"
        ):
            pending_workflows.clear(conversation_id)
            notice = build_dropped_workflow_notice(active_workflow)
            result = _run_normal_chat(request, conversation_id)
            if result.get("response"):
                result["response"] = f"{notice} {result['response']}"
            else:
                result["response"] = notice
        else:
            result = handle_pending_workflow(
                active_workflow,
                request.message,
                conversation_id,
            )
    else:
        result = _run_normal_chat(request, conversation_id)

    save_started_at = time.perf_counter()
    try:
        save_chat_turn(
            conversation_id,
            request.message,
            str(result.get("response") or ""),
            result.get("pending_workflow"),
        )
    except Exception as exc:
        _log_step_failure("chat_history_save", exc, save_started_at)

    return result


def _run_normal_chat(request: ChatRequest, conversation_id: str) -> dict[str, Any]:
    if is_cancel_message(request.message):
        return {
            "response": "There is no active request to cancel. How can I help you?",
            "conversation_id": conversation_id,
        }

    if is_price_or_bare_amount_message(request.message):
        return _price_clarification_response(
            parse_money_amount(request.message),
            conversation_id,
        )

    request_started_at = time.perf_counter()

    step = "analyzer"
    try:
        result = run_analyzer(
            request.message,
            llm
        )
        step = "payload_validation"
        data = validate_analyzer_payload(parse_agent_json(result))
    except Exception as exc:
        _log_step_failure(step, exc, request_started_at)
        return {
            "response": (
                "I couldn't safely understand that request right now. "
                "Please try again with the amount and description included."
            ),
            "conversation_id": conversation_id
        }

    intent = data.get("intent")
    if intent in {"question", "analyze"} and re.search(
        r"\b(?:can|could|would|if)\s+i\s+afford\b|\bam\s+i\s+able\s+to\s+afford\b|\baffordability\b",
        request.message,
        re.IGNORECASE,
    ):
        intent = "affordability"

    if intent == "recurring" and any(
        isinstance(tx, dict)
        and isinstance(tx.get("amount"), (int, float))
        and not isinstance(tx.get("amount"), bool)
        and tx["amount"] > 0
        and isinstance(tx.get("description"), str)
        and bool(tx["description"].strip())
        and tx.get("type") in {"expense", "income"}
        and tx.get("frequency") in {"recurring", "variable_recurring"}
        for tx in (data.get("transactions") or [])
    ):
        intent = "add_transaction"

    response = _dispatch_chat_intent(request, data, intent, conversation_id)
    logger.info(
        "intent=%s elapsed_ms=%.1f",
        intent,
        (time.perf_counter() - request_started_at) * 1000.0,
    )
    return response


def _format_recurring_due_date(date_str: str) -> str:
    due_d = date.fromisoformat(date_str)
    return f"{due_d.day} {due_d.strftime('%b %Y')}"


def _format_recurring_item_line(item: dict[str, Any]) -> str:
    desc = item["description"]
    amt = format_amount(item["amount_per_period"])
    freq = item["frequency"]
    monthly_eq = format_amount(item["monthly_equivalent"])
    yearly = format_amount(item["yearly_cost"])
    if freq == "weekly":
        period_text = f"{amt} weekly (about {monthly_eq} a month, {yearly} a year)"
    elif freq == "yearly":
        period_text = f"{amt} yearly (about {monthly_eq} a month)"
    else:
        period_text = f"{amt} monthly ({yearly} a year)"

    if item["status"] == "paused":
        return f"• {desc}: {period_text}"
    due_text = _format_recurring_due_date(item["next_due_date"])
    return f"• {desc}: {period_text}. Next due {due_text}."


def _format_recurring_chat_reply(overview: dict[str, Any]) -> str:
    items = overview.get("items", [])
    if not items:
        return (
            "You have no recurring payments set up yet. "
            "Tell me something like: I pay 999 for Netflix every month."
        )

    totals = overview["totals"]
    active_expenses = [
        item for item in items if item["type"] == "expense" and item["status"] == "active"
    ]
    active_income = [
        item for item in items if item["type"] == "income" and item["status"] == "active"
    ]
    active_saving = [
        item for item in items if item["type"] == "saving" and item["status"] == "active"
    ]
    paused_items = [item for item in items if item["status"] == "paused"]

    sections: list[str] = []

    if active_expenses:
        count = totals["count"]
        noun = "expense" if count == 1 else "expenses"
        lines = [f"You have {count} recurring {noun}."]
        lines.extend(_format_recurring_item_line(item) for item in active_expenses)
        lines.append(
            f"Monthly total: {format_amount(totals['total_monthly_equivalent'])}. "
            f"Yearly total: {format_amount(totals['total_yearly_cost'])}. "
            f"Still to pay this year: {format_amount(totals['total_remaining_this_year_cost'])}."
        )
        sections.append("\n".join(lines))

    if active_income:
        inc = totals["income"]
        lines = ["Recurring income:"]
        lines.extend(_format_recurring_item_line(item) for item in active_income)
        lines.append(
            f"Monthly total: {format_amount(inc['total_monthly_equivalent'])}. "
            f"Yearly total: {format_amount(inc['total_yearly_cost'])}."
        )
        sections.append("\n".join(lines))

    if active_saving:
        sav = totals["saving"]
        lines = ["Recurring savings:"]
        lines.extend(_format_recurring_item_line(item) for item in active_saving)
        lines.append(
            f"Monthly total: {format_amount(sav['total_monthly_equivalent'])}. "
            f"Yearly total: {format_amount(sav['total_yearly_cost'])}."
        )
        sections.append("\n".join(lines))

    if paused_items:
        lines = ["Paused (not counted):"]
        lines.extend(_format_recurring_item_line(item) for item in paused_items)
        sections.append("\n".join(lines))

    reply = "\n\n".join(sections)
    if totals.get("includes_variable_estimate"):
        reply += "\n\nVariable bills are counted at their last amount."
    return reply


def _dispatch_chat_intent(
    request: ChatRequest,
    data: dict[str, Any],
    intent: str | None,
    conversation_id: str,
) -> dict[str, Any]:

    # TRANSACTION
    if intent == "add_transaction":
        if is_price_or_bare_amount_message(request.message):
            return _price_clarification_response(
                parse_money_amount(request.message),
                conversation_id,
            )

        transactions = data.get("transactions", [])

        if not transactions:
            return {
                "response": "I couldn't find a transaction to add.",
                "conversation_id": conversation_id,
            }

        if not has_transaction_write_intent(request.message) and all(
            transaction_needs_description(t) for t in transactions
        ):
            return _price_clarification_response(
                parse_money_amount(request.message),
                conversation_id,
            )

        complete_transactions = []
        incomplete_transactions = []
        invalid_date_transactions = []
        missing_amount_transactions = []
        recurring_transactions = []
        for transaction in transactions:
            apply_explicit_income_description(
                transaction,
                request.message
            )
            if transaction.get("amount") is None:
                missing_amount_transactions.append(transaction)
                continue
            raw_date = transaction.get("date")
            if raw_date is not None and str(raw_date).strip() != "":
                normalized_date, date_error = validate_chat_transaction_date(raw_date)
                if date_error:
                    invalid_date_transactions.append(transaction)
                    continue
                transaction["date"] = normalized_date

            if transaction_needs_description(transaction):
                incomplete_transactions.append(transaction)
            elif _is_recurring_rule_candidate(transaction):
                recurring_transactions.append(transaction)
            else:
                complete_transactions.append(prepare_transaction(transaction))

        seen_keys = {_transaction_duplicate_key(t) for t in get_transactions()}
        non_duplicates = []
        duplicate_transactions = []
        for transaction in complete_transactions:
            key = _transaction_duplicate_key(transaction)
            if key in seen_keys:
                duplicate_transactions.append(transaction)
            else:
                seen_keys.add(key)
                non_duplicates.append(transaction)

        if non_duplicates:
            add_transactions(non_duplicates)

        if missing_amount_transactions or invalid_date_transactions or incomplete_transactions or duplicate_transactions:
            prefix = ""
            if non_duplicates:
                saved_parts = ", ".join(
                    f"{t['description']} ({format_amount(t['amount'])})"
                    for t in non_duplicates
                )
                prefix = f"Saved {saved_parts}. "
            return _advance_transaction_workflow(
                conversation_id,
                request.message,
                request.month,
                incomplete_transactions,
                duplicate_transactions,
                has_saved=bool(non_duplicates),
                prefix_text=prefix,
                transactions_added=len(non_duplicates) or None,
                pending_invalid_dates=invalid_date_transactions,
                pending_missing_amounts=missing_amount_transactions,
                pending_recurring=recurring_transactions,
            )

        if recurring_transactions:
            prefix = ""
            if non_duplicates:
                saved_parts = ", ".join(
                    f"{t['description']} ({format_amount(t['amount'])})"
                    for t in non_duplicates
                )
                prefix = f"Saved {saved_parts}. "
            return _start_recurring_rule_confirmation(
                recurring_transactions[0],
                request.message,
                request.month,
                conversation_id,
                prefix_text=prefix,
                transactions_added=len(non_duplicates) or None,
            )

        added_transactions = non_duplicates

        if len(added_transactions) == 1:
            transaction = added_transactions[0]

            return {
                "response": transaction_response(transaction),
                "transactions_added": 1,
                "conversation_id": conversation_id,
            }

        descriptions = ", ".join(
            t.get("description") or "transaction"
            for t in added_transactions
        )

        return {
            "response": (
                f"Done. {len(added_transactions)} transactions "
                f"have been recorded: {descriptions}."
            ),
            "transactions_added": len(added_transactions),
            "conversation_id": conversation_id,
        }

    # BUDGET
    if intent == "add_budget":
        budget = data.get("budget")

        if not budget or not budget.get("category"):
            return {
                "response": "Please provide the budget category and amount.",
                "conversation_id": conversation_id,
            }

        if budget.get("amount") is None:
            pending_workflows.save(
                conversation_id,
                PendingWorkflow(
                    kind="budget_amount",
                    original_message=request.message,
                    month=request.month,
                    slots={"category": budget["category"]},
                    missing_fields=["amount"],
                ),
            )
            return {
                "response": f"What budget amount would you like to set for {budget['category']}?",
                "pending_workflow": "budget_amount",
                "conversation_id": conversation_id,
            }

        saved_budget = add_budget(
            budget["category"],
            budget["amount"]
        )

        return {
            "response": budget_response(saved_budget),
            "conversation_id": conversation_id,
        }

    # GOAL
    if intent == "add_goal":
        goal = data.get("goal")

        if not goal or not " ".join((goal.get("name") or "").strip().split()):
            return {
                "response": "Please provide the goal and target amount.",
                "conversation_id": conversation_id,
            }

        normalized_deadline, deadline_error = validate_goal_deadline(goal.get("deadline"))
        if deadline_error:
            return {
                "response": deadline_error,
                "conversation_id": conversation_id,
            }
        goal["deadline"] = normalized_deadline

        if goal.get("target") is None:
            pending_workflows.save(
                conversation_id,
                PendingWorkflow(
                    kind="goal_target",
                    original_message=request.message,
                    month=request.month,
                    slots={"goal": goal},
                    missing_fields=["target"],
                ),
            )
            return {
                "response": f"What is your target amount for the {goal['name']} goal?",
                "pending_workflow": "goal_target",
                "conversation_id": conversation_id,
            }

        return save_goal_or_prompt_name(
            goal,
            request.message,
            request.month,
            conversation_id,
        )

    # GOAL CONTRIBUTION
    if intent == "contribute_goal":
        goal = data.get("goal")

        if not goal:
            return {
                "response": "Please provide the goal and amount.",
                "conversation_id": conversation_id,
            }

        if not goal.get("name") or goal.get("current") is None:
            return {
                "response": "Please provide the goal name and amount saved.",
                "conversation_id": conversation_id,
            }

        matches = find_goals_for_contribution(goal["name"])

        if len(matches) > 1:
            names = ", ".join(g["name"] for g in matches)
            return {
                "response": (
                    f"I found several goals matching '{goal['name']}': {names}. "
                    "Please repeat your message with the full goal name."
                ),
                "conversation_id": conversation_id,
            }

        if not matches:
            all_goals = get_goals()
            if not all_goals:
                return {
                    "response": "You don't have any goals yet.",
                    "conversation_id": conversation_id,
                }
            names = ", ".join(g["name"] for g in all_goals)
            return {
                "response": (
                    f"I couldn't find a goal matching '{goal['name']}'. "
                    f"Your goals: {names}."
                ),
                "conversation_id": conversation_id,
            }

        existing_goal = matches[0]

        amount = goal["current"]
        return contribute_to_goal(existing_goal, amount, conversation_id)

    # DELETE
    if intent == "delete":
        transaction_id = data.get("transaction_id")

        if not transaction_id:
            return {
                "response": "Please provide the transaction you want to delete.",
                "conversation_id": conversation_id,
            }

        transaction = get_transaction_by_id(transaction_id)
        if not transaction:
            return {
                "response": f"Transaction #{transaction_id} was not found.",
                "conversation_id": conversation_id,
            }

        pending_workflows.save(
            conversation_id,
            PendingWorkflow(
                kind="delete_confirmation",
                original_message=request.message,
                month=request.month,
                slots={
                    "transaction_id": transaction_id,
                    "transaction": transaction,
                },
                missing_fields=["confirmation"],
            ),
        )

        amount_text = format_amount(transaction["amount"])
        description = transaction.get("description") or "No description"
        category = transaction.get("category") or "unknown"
        tx_date = transaction.get("date") or "unknown date"
        return {
            "response": (
                f"Are you sure you want to delete transaction #{transaction_id}: "
                f"{description} ({amount_text}, {category}, {tx_date})? "
                "Reply 'yes' to confirm or 'cancel' to keep it."
            ),
            "pending_workflow": "delete_confirmation",
            "conversation_id": conversation_id,
        }

    # UPDATE
    if intent == "update":
        transaction_id = data.get("transaction_id")
        update = data.get("update")
        cleaned_update = (
            {k: v for k, v in update.items() if v is not None}
            if isinstance(update, dict)
            else {}
        )

        if not transaction_id or not cleaned_update:
            return {
                "response": "Please provide the transaction you want to update.",
                "conversation_id": conversation_id,
            }

        if "date" in cleaned_update:
            return {
                "response": "Changing a transaction's date from chat isn't supported yet. Please resend the update without the date.",
                "conversation_id": conversation_id,
            }

        try:
            updated = update_transaction(
                transaction_id,
                cleaned_update,
            )
        except ValueError as error:
            return {
                "response": str(error),
                "conversation_id": conversation_id,
            }

        if not updated:
            return {
                "response": f"Transaction #{transaction_id} was not found.",
                "conversation_id": conversation_id,
            }

        return {
            "response": update_response(),
            "conversation_id": conversation_id,
        }

    # ANALYSIS
    if intent == "recurring":
        overview = get_recurring_overview()
        return {
            "response": _format_recurring_chat_reply(overview),
            "conversation_id": conversation_id,
        }

    if intent == "goals":
        plan = calculate_plan("goals", month=request.month)

        return handle_plan_response(
            request.message,
            plan,
            conversation_id=conversation_id,
        )

    if intent == "budget":
        plan = calculate_plan("budget", month=request.month)

        return handle_plan_response(
            request.message,
            plan,
            conversation_id=conversation_id,
        )

    if intent == "affordability":
        parsed_amount = parse_money_amount(request.message)
        amount = parsed_amount if parsed_amount is not None else data.get("amount")
        item = extract_purchase_item(request.message)
        requested_context = extract_requested_context(request.message)

        if amount is None:
            pending_workflows.save(
                conversation_id,
                PendingWorkflow(
                    kind="affordability_amount",
                    original_message=request.message,
                    month=request.month,
                    slots={
                        "item": item,
                        "requested_context": requested_context,
                    },
                    missing_fields=["amount"],
                ),
            )
            prompt_text = (
                f"What is the price of the {item}?"
                if item
                else "Please provide the purchase amount."
            )
            return {
                "response": prompt_text,
                "awaiting_affordability_amount": True,
                "pending_workflow": "affordability_amount",
                "conversation_id": conversation_id,
            }

        return execute_affordability_or_what_if(
            "affordability",
            request.message,
            amount,
            request.month,
            conversation_id,
            item=item,
            requested_context=requested_context,
        )

    if intent == "what_if":
        parsed_amount = parse_money_amount(request.message)
        amount = parsed_amount if parsed_amount is not None else data.get("amount")
        item = extract_purchase_item(request.message)
        requested_context = extract_requested_context(request.message)

        if amount is None:
            pending_workflows.save(
                conversation_id,
                PendingWorkflow(
                    kind="what_if_amount",
                    original_message=request.message,
                    month=request.month,
                    slots={
                        "item": item,
                        "requested_context": requested_context,
                    },
                    missing_fields=["amount"],
                ),
            )
            return {
                "response": "What amount would you like me to use for this what-if calculation?",
                "pending_workflow": "what_if_amount",
                "conversation_id": conversation_id,
            }

        return execute_affordability_or_what_if(
            "what_if",
            request.message,
            amount,
            request.month,
            conversation_id,
            item=item,
            requested_context=requested_context,
        )

    plan = calculate_plan("analyze", month=request.month)

    response = handle_plan_response(
        request.message,
        plan,
        conversation_id=conversation_id,
    )

    return response
