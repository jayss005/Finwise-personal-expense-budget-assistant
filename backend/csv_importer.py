import csv
from datetime import datetime

from database.operations import get_transactions, add_transaction


def normalize_date(value):
    if not value:
        return None

    value = str(value).strip()

    formats = [
        "%Y-%m-%d",
        "%d-%m-%Y",
        "%d/%m/%Y",
        "%m/%d/%Y",
        "%Y/%m/%d",
        "%d %b %Y",
        "%d-%b-%Y",
    ]

    for fmt in formats:
        try:
            return datetime.strptime(value, fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass

    return None


def clean_amount(value):
    if value is None:
        return 0

    text = str(value).strip()

    if not text:
        return 0

    text = (
        text
        .replace(",", "")
        .replace("₹", "")
        .replace("$", "")
        .replace(" ", "")
    )

    # Handle amounts such as (500)
    if text.startswith("(") and text.endswith(")"):
        text = "-" + text[1:-1]

    try:
        return abs(float(text))
    except ValueError:
        return 0


def is_negative_amount(value):
    text = str(value or "").strip().replace(",", "").replace("₹", "").replace("$", "")
    return text.startswith("-") or (text.startswith("(") and text.endswith(")"))


def normalize_transaction_type(value):
    normalized = str(value or "").strip().lower()
    aliases = {
        "income": "income",
        "credit": "income",
        "expense": "expense",
        "debit": "expense",
        "saving": "saving",
        "savings": "saving",
        "refund": "refund",
        "transfer": "transfer",
    }
    return aliases.get(normalized)


def get_value(row, possible_names):
    for name in possible_names:
        value = row.get(name)

        if value is not None and str(value).strip():
            return value

    return None


def find_column(fieldnames, possible_names):
    normalized = {
        str(name).strip().lower(): name
        for name in (fieldnames or [])
        if name
    }

    for name in possible_names:
        column = normalized.get(name.lower())
        if column:
            return column

    return None


def inspect_csv(file_path):
    """Describe a CSV's structure without creating transactions."""
    date_names = ["date", "transaction date", "transactiondate", "txn date"]
    description_names = [
        "description", "details", "merchant", "narration",
        "particulars", "remarks"
    ]
    amount_names = ["amount", "transaction amount"]
    debit_names = ["debit", "debit amount", "withdrawal", "withdrawal amount"]
    credit_names = ["credit", "credit amount", "deposit", "deposit amount"]
    type_names = ["type", "transaction type"]

    with open(file_path, "r", encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        columns = reader.fieldnames or []
        rows = list(reader)

    detected_fields = {
        "date": find_column(columns, date_names),
        "description": find_column(columns, description_names),
        "amount": find_column(columns, amount_names),
        "debit": find_column(columns, debit_names),
        "credit": find_column(columns, credit_names),
        "type": find_column(columns, type_names),
    }

    issues = []
    questions = []

    if not detected_fields["date"]:
        issues.append(
            "No date column was detected. Monthly and recurring-spending insights will be unavailable."
        )

    if not detected_fields["description"]:
        issues.append(
            "No description column was detected. Category and recurring-payment detection may be limited."
        )

    if not (
        detected_fields["amount"]
        or detected_fields["debit"]
        or detected_fields["credit"]
    ):
        issues.append(
            "No amount, debit, or credit column was detected, so this file cannot be analyzed yet."
        )

    if (
        detected_fields["amount"]
        and not detected_fields["debit"]
        and not detected_fields["credit"]
        and not detected_fields["type"]
    ):
        questions.append({
            "id": "amount_direction",
            "prompt": "This file has one amount column but no debit, credit, or type column. What do positive amounts mean?",
            "options": [
                {"value": "positive_income", "label": "Money received"},
                {"value": "positive_expense", "label": "Money spent"},
            ],
        })

    has_amount_data = bool(
        detected_fields["amount"]
        or detected_fields["debit"]
        or detected_fields["credit"]
    )

    return {
        "columns": columns,
        "row_count": len(rows),
        "detected_fields": detected_fields,
        "issues": issues,
        "questions": questions,
        "can_analyze": has_amount_data,
    }


def detect_type(description, amount, is_credit=False):
    text = description.lower()

    if any(word in text for word in [
        "refund",
        "cashback",
        "reversal",
        "refund received"
    ]):
        return "refund"

    if any(word in text for word in [
        "transfer",
        "upi transfer",
        "self transfer",
        "fund transfer"
    ]):
        return "transfer"

    if any(word in text for word in [
        "saving",
        "savings",
        "recurring deposit",
        "investment",
        "fixed deposit"
    ]):
        return "saving"

    if any(word in text for word in [
        "salary",
        "payroll",
        "stipend",
        "scholarship",
        "bonus"
    ]):
        return "income"

    if is_credit:
        return "income"

    return "expense"


def detect_category(description, transaction_type):
    text = description.lower()

    if transaction_type == "income":
        return "Income"

    if transaction_type == "refund":
        return "Refund"

    if transaction_type == "transfer":
        return "Transfer"

    if transaction_type == "saving":
        return "Savings"

    categories = {
        "food": [
            "food",
            "restaurant",
            "swiggy",
            "zomato",
            "grocery",
            "groceries",
            "cafe",
            "coffee"
        ],

        "transport": [
            "uber",
            "ola",
            "fuel",
            "petrol",
            "diesel",
            "bus",
            "train",
            "metro"
        ],

        "subscription": [
            "netflix",
            "spotify",
            "prime",
            "youtube",
            "subscription"
        ],

        "rent": [
            "rent",
            "housing"
        ],

        "shopping": [
            "amazon",
            "flipkart",
            "shopping"
        ],

        "utilities": [
            "electricity",
            "water bill",
            "internet",
            "wifi",
            "mobile bill"
        ],

        "emi": [
            "emi",
            "installment"
        ]
    }

    for category, keywords in categories.items():

        if any(keyword in text for keyword in keywords):
            return category.title()

    return "Other"


def is_duplicate(transaction, existing):
    tx_description = (transaction.get("description") or "").lower()
    for item in existing:
        item_description = (item.get("description") or "").lower()
        if (
            item["date"] == transaction["date"]
            and item_description == tx_description
            and float(item["amount"])
            == float(transaction["amount"])
            and item["type"]
            == transaction["type"]
        ):
            return True

    return False


def parse_csv(
    file_path,
    amount_direction=None,
    use_declared_type=False,
    allow_missing_description=False,
    use_current_date_for_missing=True,
):

    transactions = []
    duplicates = []

    existing = get_transactions()

    with open(
        file_path,
        "r",
        encoding="utf-8-sig",
        newline=""
    ) as file:

        reader = csv.DictReader(file)

        for row in reader:

            # --------------------------------
            # DATE
            # --------------------------------

            date_value = get_value(
                row,
                [
                    "date",
                    "Date",
                    "transaction date",
                    "Transaction Date",
                    "TransactionDate",
                    "txn date",
                    "Txn Date"
                ]
            )

            transaction_date = normalize_date(date_value)

            if not transaction_date and use_current_date_for_missing:
                transaction_date = datetime.today().strftime("%Y-%m-%d")


            # --------------------------------
            # DESCRIPTION
            # --------------------------------

            description = get_value(
                row,
                [
                    "description",
                    "Description",
                    "details",
                    "Details",
                    "merchant",
                    "Merchant",
                    "narration",
                    "Narration",
                    "particulars",
                    "Particulars",
                    "remarks",
                    "Remarks"
                ]
            )

            if not description and not allow_missing_description:
                continue

            description = str(description).strip() if description else "Unlabelled transaction"


            # --------------------------------
            # BANK DEBIT / CREDIT
            # --------------------------------

            debit_value = get_value(
                row,
                [
                    "debit",
                    "Debit",
                    "Debit Amount",
                    "debit amount",
                    "Withdrawal",
                    "withdrawal",
                    "Withdrawal Amount",
                    "withdrawal amount"
                ]
            )

            credit_value = get_value(
                row,
                [
                    "credit",
                    "Credit",
                    "Credit Amount",
                    "credit amount",
                    "Deposit",
                    "deposit",
                    "Deposit Amount",
                    "deposit amount"
                ]
            )


            debit = clean_amount(debit_value)
            credit = clean_amount(credit_value)


            # --------------------------------
            # OLD SINGLE AMOUNT FORMAT
            # --------------------------------

            if debit == 0 and credit == 0:

                amount_value = get_value(
                    row,
                    [
                        "amount",
                        "Amount",
                        "transaction amount",
                        "Transaction Amount"
                    ]
                )

                amount = clean_amount(amount_value)

                if amount == 0:
                    continue

                declared_type = None
                if use_declared_type:
                    declared_type = normalize_transaction_type(
                        get_value(row, ["type", "Type", "transaction type", "Transaction Type"])
                    )

                if declared_type:
                    transaction_type = declared_type
                elif amount_direction in {"positive_income", "positive_expense"}:
                    positive_is_income = amount_direction == "positive_income"
                    is_income = positive_is_income != is_negative_amount(amount_value)
                    transaction_type = "income" if is_income else "expense"
                else:
                    transaction_type = detect_type(
                        description,
                        amount
                    )


            # --------------------------------
            # BANK FORMAT
            # --------------------------------

            else:

                if credit > 0:

                    amount = credit

                    transaction_type = detect_type(
                        description,
                        amount,
                        is_credit=True
                    )

                elif debit > 0:

                    amount = debit

                    transaction_type = detect_type(
                        description,
                        amount,
                        is_credit=False
                    )

                else:
                    continue


            # --------------------------------
            # CATEGORY
            # --------------------------------

            category = detect_category(
                description,
                transaction_type
            )


            # --------------------------------
            # TRANSACTION OBJECT
            # --------------------------------

            transaction = {
                "description": description,
                "amount": amount,
                "type": transaction_type,
                "category": category,
                "frequency": "one_time",
                "date": transaction_date,
                "total_amount": None,
                "installment_amount": None,
                "installments_total": None,
                "installments_paid": 0
            }


            # --------------------------------
            # DUPLICATE CHECK
            # --------------------------------

            if is_duplicate(
                transaction,
                existing
            ):

                duplicates.append(
                    transaction
                )

                continue


            transactions.append(
                transaction
            )

            existing.append(
                transaction
            )


    return transactions, duplicates


def import_csv(file_path):

    transactions, duplicates = parse_csv(
        file_path
    )

    for transaction in transactions:

        add_transaction(
            transaction
        )

    return {
        "imported": len(transactions),
        "duplicates": len(duplicates),
        "transactions": transactions,
        "duplicate_transactions": duplicates
    }


def preview_csv(file_path, amount_direction=None, quick_analysis=False):

    transactions, duplicates = parse_csv(
        file_path,
        amount_direction=amount_direction,
        use_declared_type=quick_analysis,
        allow_missing_description=quick_analysis,
        use_current_date_for_missing=not quick_analysis,
    )

    return {
        "total": (
            len(transactions)
            + len(duplicates)
        ),
        "new_transactions": len(transactions),
        "duplicates": len(duplicates),
        "transactions": transactions,
        "duplicate_transactions": duplicates
    }
