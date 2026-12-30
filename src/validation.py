import re


def validate(row):
    if not isinstance(row, dict) or set(row) != {"id", "category", "amount_cents"}:
        raise ValueError("Unexpected fields")
    for field in ("id", "category"):
        if not isinstance(row[field], str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", row[field]):
            raise ValueError("Invalid identifier or category")
    amount = row["amount_cents"]
    if type(amount) is not int or not 0 <= amount <= 999999999:
        raise ValueError("Invalid amount")
    return row
