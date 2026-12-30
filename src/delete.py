def execute(event, db, table):
    args = event.get("queryStringParameters") or {}
    if set(args) != {"id"} or not re.fullmatch("app-[A-Za-z0-9_-]{1,32}", args["id"]):
        raise ValueError()
    result = db.delete_item(TableName=table, Key={"id": {"S": args["id"]}}, ReturnValues="ALL_OLD")
    if not result.get("Attributes"):
        return response(404, {"error": "Missing"})
    return response(200, {"deleted": args["id"]})
