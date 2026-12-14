from database.operations import (
    get_financial_summary,
    get_budgets,
    get_goals,
    get_transactions
)
from date_utils import today_ist


def _attach_requested_context(
    result: dict,
    summary: dict,
    budget_status: list[dict],
    goal_status: list[dict],
    requested_context: list[str] | None,
) -> dict:
    """Attach deterministically computed extra context requested by the user."""
    context_items = list(dict.fromkeys(requested_context or []))
    if not context_items:
        return result

    supported = [item for item in context_items if item in {"budget", "savings", "income", "goals"}]
    if supported:
        result["requested_context"] = supported

    if "budget" in supported:
        result["budgets"] = budget_status
        result["budget_summary"] = {
            "total_budget": round(sum(b["budget"] for b in budget_status), 2),
            "total_spent": round(sum(b["spent"] for b in budget_status), 2),
            "total_remaining": round(sum(b["remaining"] for b in budget_status), 2),
        }

    if "savings" in supported:
        result["savings"] = summary["savings"]

    if "income" in supported:
        result["income"] = summary["income"]

    if "goals" in supported:
        result["goals"] = goal_status

    return result


def calculate_plan(
    question_type=None,
    amount=None,
    month=None,
    item=None,
    requested_context=None,
):
    summary = get_financial_summary(month)
    transactions = get_transactions()
    budgets = get_budgets()
    goals = get_goals()
    if not transactions and not budgets and not goals:
        return {
             "no_data": True
        }
    current_month = month or today_ist().strftime("%Y-%m")

    # Current month transactions
    current_transactions = [
        t for t in transactions
        if t.get("date", "").startswith(current_month)
    ]

    # -------------------------
    # RECURRING EXPENSES
    # -------------------------
    recurring = [
        t for t in current_transactions
        if t["frequency"] in ("recurring", "variable_recurring")
    ]

    monthly_recurring = sum(
        t["amount"] for t in recurring
        if t["type"] == "expense"
    )

    # -------------------------
    # EMI
    # -------------------------
    emi = [
        t for t in current_transactions
        if t["frequency"] == "emi"
    ]

    monthly_emi = sum(
        t.get("installment_amount") or t["amount"]
        for t in emi
    )

    # -------------------------
    # BUDGETS
    # -------------------------
    budget_status = []

    for budget in budgets:
        spent = sum(
            t["amount"]
            for t in current_transactions
            if t["type"] == "expense"
            and t["category"].lower() == budget["category"].lower()
        )

        percentage = (
            spent / budget["amount"] * 100
            if budget["amount"]
            else 0
        )

        status = (
            "over"
            if percentage > 100
            else "near_limit"
            if percentage >= 80
            else "within"
        )

        budget_status.append({
            "category": budget["category"],
            "budget": budget["amount"],
            "spent": round(spent, 2),
            "remaining": round(
                budget["amount"] - spent, 2
            ),
            "percentage": round(percentage, 2),
            "status": status
        })

    # -------------------------
    # GOALS
    # -------------------------
    goal_status = []

    for goal in goals:
        remaining = max(
            goal["target"] - goal["current"],
            0
        )

        progress = (
            goal["current"] / goal["target"] * 100
            if goal["target"]
            else 0
        )

        goal_status.append({
            "name": goal["name"],
            "target": goal["target"],
            "current": goal["current"],
            "remaining": round(remaining, 2),
            "progress": round(progress, 2),
            "deadline": goal["deadline"]
        })

    # -------------------------
    # QUESTION-SPECIFIC OUTPUT
    # -------------------------

    if question_type == "recurring":
        return {
            "monthly_recurring": round(
                monthly_recurring, 2
            ),
            "monthly_emi": round(
                monthly_emi, 2
            )
        }

    if question_type == "goals":
        return {
            "goals": goal_status
        }

    if question_type == "budget":
        return {
            "budgets": budget_status
        }

    if question_type in {"affordability", "what_if"}:
        if amount is None:
            return {
                "error": "Purchase amount missing."
            }

        remaining = summary["remaining"]
        result = {
            "purchase_amount": amount,
            "current_remaining": remaining,
            "remaining_after_purchase": round(remaining - amount, 2),
        }
        if question_type == "affordability":
            result["affordable"] = remaining >= amount
        if item:
            result["item"] = item
        if month:
            result["month"] = current_month
        return _attach_requested_context(
            result,
            summary,
            budget_status,
            goal_status,
            requested_context,
        )

    # -------------------------
    # GENERAL ANALYSIS
    # -------------------------

    return {
        **summary,
        "budgets": budget_status,
        "goals": goal_status,
        "monthly_recurring":
            round(monthly_recurring, 2),
        "monthly_emi":
            round(monthly_emi, 2)
    }
