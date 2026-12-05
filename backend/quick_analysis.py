from collections import defaultdict


def _amount(transaction):
    try:
        return abs(float(transaction.get("amount", 0)))
    except (TypeError, ValueError):
        return 0.0


def _rounded(value):
    return round(value, 2)


def build_quick_report(transactions):
    """Calculate a statement report without reading from or writing to SQLite."""
    income = expenses = savings = refunds = 0.0
    categories = defaultdict(float)
    monthly = defaultdict(lambda: {"income": 0.0, "expenses": 0.0, "savings": 0.0})
    expenses_by_description = defaultdict(lambda: {"count": 0, "amount": 0.0})
    expense_items = []
    undated_transactions = 0

    for transaction in transactions:
        amount = _amount(transaction)
        transaction_type = str(transaction.get("type", "expense")).lower()
        category = transaction.get("category") or "Other"
        date_value = str(transaction.get("date") or "")
        month = date_value[:7] if len(date_value) >= 7 else None

        if transaction_type == "income":
            income += amount
            if month:
                monthly[month]["income"] += amount
        elif transaction_type == "saving":
            savings += amount
            if month:
                monthly[month]["savings"] += amount
        elif transaction_type == "refund":
            refunds += amount
        elif transaction_type == "expense":
            expenses += amount
            categories[category] += amount
            description = str(transaction.get("description") or "Unlabelled transaction").strip()
            key = description.lower()
            expenses_by_description[key]["count"] += 1
            expenses_by_description[key]["amount"] += amount
            expense_items.append({
                "description": description,
                "amount": _rounded(amount),
                "category": category,
                "date": transaction.get("date"),
            })
            if month:
                monthly[month]["expenses"] += amount

        if not month:
            undated_transactions += 1

    actual_expenses = expenses - refunds
    category_breakdown = [
        {"category": category, "amount": _rounded(amount)}
        for category, amount in sorted(categories.items(), key=lambda item: item[1], reverse=True)
    ]
    largest_expenses = sorted(expense_items, key=lambda item: item["amount"], reverse=True)[:5]
    recurring = [
        {
            "description": next(
                item["description"]
                for item in expense_items
                if item["description"].lower() == description
            ),
            "occurrences": values["count"],
            "total": _rounded(values["amount"]),
        }
        for description, values in expenses_by_description.items()
        if values["count"] >= 2
    ]
    recurring.sort(key=lambda item: item["total"], reverse=True)

    monthly_breakdown = [
        {
            "month": month,
            "income": _rounded(values["income"]),
            "expenses": _rounded(values["expenses"]),
            "savings": _rounded(values["savings"]),
        }
        for month, values in sorted(monthly.items())
    ]

    return {
        "transaction_count": len(transactions),
        "income": _rounded(income),
        "expenses": _rounded(actual_expenses),
        "savings": _rounded(savings),
        "refunds": _rounded(refunds),
        "available_balance": _rounded(income - actual_expenses - savings),
        "category_breakdown": category_breakdown,
        "largest_expenses": largest_expenses,
        "recurring_expenses": recurring,
        "monthly_breakdown": monthly_breakdown,
        "undated_transactions": undated_transactions,
    }


def build_fallback_insights(report):
    """Provide a transparent local fallback if the advisor service is unavailable."""
    def money(value):
        return f"₹{value:,.0f}"

    insights = [
        (
            f"This statement contains {report['transaction_count']} transaction(s). "
            f"Money received was {money(report['income'])}, while expenses were "
            f"{money(report['expenses'])}."
        ),
        (
            f"The statement-level available balance after recorded savings is "
            f"{money(report['available_balance'])}."
        ),
    ]

    if report["category_breakdown"]:
        top_category = report["category_breakdown"][0]
        insights.append(
            f"Your highest spending category was {top_category['category']} "
            f"at {money(top_category['amount'])}."
        )

    if report["recurring_expenses"]:
        recurring = report["recurring_expenses"][0]
        insights.append(
            f"{recurring['description']} appeared {recurring['occurrences']} times, "
            f"totalling {money(recurring['total'])}; it may be a recurring expense."
        )

    return "\n\n".join(f"- {insight}" for insight in insights)
