"""Run exactly the console payloads. No SDK, network, AWS config or credentials."""
import contextlib
import copy
import io
import json
import sys
import types
import unittest
from unittest.mock import Mock, patch

from build import ROOT

TEMPLATE = json.loads((ROOT / "template.json").read_bytes())
SAMPLE = (ROOT / "samples" / "orders.csv").read_bytes()
ORDER = {"id": "sample", "category": "books", "amount_cents": 750}
CONTEXT = types.SimpleNamespace(aws_request_id="test-id")


class ConditionalFailed(Exception):
    pass


class MemoryTable:
    exceptions = types.SimpleNamespace(ConditionalCheckFailedException=ConditionalFailed)

    def __init__(self):
        self.items = {}
        self.transactions = 0

    def get_item(self, *, TableName, Key, ConsistentRead):
        item = self.items.get(Key["id"]["S"])
        return {"Item": copy.deepcopy(item)} if item else {}

    def put_item(self, *, TableName, Item, ConditionExpression):
        key = Item["id"]["S"]
        if key in self.items and ConditionExpression == "attribute_not_exists(id)":
            raise ConditionalFailed()
        self.items[key] = Item

    def delete_item(self, *, TableName, Key, ReturnValues):
        return {"Attributes": self.items.pop(Key["id"]["S"], None)}

    def transact_write_items(self, *, TransactItems):
        batch = [p["Put"] for p in TransactItems]
        if batch[0]["ConditionExpression"] != "attribute_not_exists(id)":
            raise AssertionError("Unprotected receipt")
        self.put_item(**batch[0])
        for put in batch[1:]:
            row = put["Item"]
            self.items[row["id"]["S"]] = row
        self.transactions += 1

    def update_item(self, *, TableName, Key, UpdateExpression, ExpressionAttributeNames,
                    ExpressionAttributeValues, ConditionExpression):
        self.items[Key["id"]["S"]][ExpressionAttributeNames["#n"]] = ExpressionAttributeValues[":sent"]

    def scan(self, *, TableName, ConsistentRead, Limit, ExclusiveStartKey=None):
        keys = sorted(self.items)
        if ExclusiveStartKey:
            keys = [k for k in keys if k > ExclusiveStartKey["id"]["S"]]
        result = {"Items": [self.items[k] for k in keys[:Limit]]}
        if len(keys) > Limit:
            result["LastEvaluatedKey"] = {"id": {"S": keys[Limit - 1]}}
        return result


class Handlers(unittest.TestCase):
    def setUp(self):
        self.db = MemoryTable()
        self.s3, self.sqs, self.sns, self.secrets = Mock(), Mock(), Mock(), Mock()
        self.secrets.get_secret_value.return_value = {"SecretString": "placeholder"}
        self.clients = dict(dynamodb=self.db, s3=self.s3, sqs=self.sqs, sns=self.sns,
                            secretsmanager=self.secrets)
        self.enterContext(patch.dict(sys.modules, boto3=types.SimpleNamespace(
            client=self.clients.__getitem__)))
        env = dict(BUCKET="demo", TABLE="data", SECRET="ref", QUEUE="jobs", TOPIC="topic")
        self.logs = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.code = {}
        for name in ("Ingest", "Worker", "Get", "Post", "Delete"):
            source = TEMPLATE["Resources"][name]["Properties"]["Code"]["ZipFile"]
            self.code[name] = {}
            exec(compile(source, name, "exec"), self.code[name])
            self.code[name]["os"] = types.SimpleNamespace(environ=env)

    def upload(self, data=SAMPLE, version="v1", bucket="demo", key="incoming/a+b%2Bc.csv"):
        self.s3.get_object.return_value = {"Body": io.BytesIO(data)}
        event = {"Records": [{"s3": {"bucket": {"name": bucket},
                                    "object": {"key": key, "versionId": version}}}]}
        self.code["Ingest"]["handler"](event, CONTEXT)
        return self.sqs.send_message.call_args.kwargs["MessageBody"]

    def consume(self, body):
        self.code["Worker"]["handler"]({"Records": [{"body": body}]}, CONTEXT)

    def api(self, name, status, query=None, body=None):
        result = self.code[name]["handler"]({"queryStringParameters": query, "body": body}, CONTEXT)
        self.assertEqual(result["statusCode"], status)
        return json.loads(result["body"])

    def test_upload_to_api_and_notification(self):
        message = self.upload()
        self.s3.get_object.assert_called_once_with(Bucket="demo", Key="incoming/a b+c.csv",
                                                   VersionId="v1")
        self.secrets.get_secret_value.assert_called_once_with(SecretId="ref")
        self.assertEqual(self.sqs.send_message.call_args.kwargs["QueueUrl"], "jobs")
        job = json.loads(message)["job"]
        self.consume(message)
        receipt = self.api("Get", 200, {"id": "file-" + job})
        self.assertEqual((receipt["rows"], receipt["notification"]), (3, "sent"))
        row = self.api("Get", 200, {"id": "row-" + job + "-demo-001"})
        self.assertEqual(row["amount_cents"], 1599)
        self.assertEqual(len(self.api("Get", 200)["items"]), 4)
        self.assertEqual(json.loads(self.sns.publish.call_args.kwargs["Message"]),
                         {"id": "file-" + job, "rows": 3})
        self.assertNotIn("placeholder", message + self.logs.getvalue())
        self.assertNotIn("books", self.logs.getvalue())

    def test_duplicate_delivery_and_new_version(self):
        self.consume(self.upload())
        self.consume(self.upload())
        self.consume(self.upload(version="v2"))
        self.assertEqual((self.db.transactions, self.sns.publish.call_count), (2, 2))
        self.assertEqual(len(self.db.items), 8)

    def test_fingerprint_depends_on_key_but_job_does_not(self):
        first = json.loads(self.upload())
        self.secrets.get_secret_value.return_value = {"SecretString": "another-placeholder"}
        second = json.loads(self.upload())
        self.assertEqual(first["job"], second["job"])
        self.assertNotEqual(first["tag"], second["tag"])

    def test_publish_retry_does_not_repeat_writes(self):
        message = self.upload()
        self.sns.publish.side_effect = [RuntimeError(), {}]
        with self.assertRaises(RuntimeError):
            self.consume(message)
        self.assertEqual(next(iter(self.db.items.values()))["notification"]["S"], "pending")
        self.consume(message)
        self.assertEqual(self.db.transactions, 1)
        self.assertEqual(self.sns.publish.call_count, 2)

    def test_write_failure_propagates_before_notification(self):
        self.db.transact_write_items = Mock(side_effect=RuntimeError())
        with self.assertRaises(RuntimeError):
            self.consume(self.upload())
        self.sns.publish.assert_not_called()

    def test_invalid_csv_not_queued(self):
        header = b"id,category,amount_cents\n"
        for data in [b"\xff", b"x" * 65537, header, b"wrong,header\nx,2",
                     header + b"x,y,-1", header + b"x,y,1\nx,z,2",
                     header + b"x,y,3,4", header + b'x,y,"6', header + b"x,y",
                     header + b"=unsafe,y,4", header + b"x,y,1234567890",
                     header + b"".join(f"x{i},y,3\n".encode() for i in range(51))]:
            with self.subTest(length=len(data)), self.assertRaises(ValueError):
                self.upload(data)
        self.sqs.send_message.assert_not_called()

    def test_utf8_bom_and_max_rows(self):
        data = b"\xef\xbb\xbfid,category,amount_cents\r\n"
        data += b"".join(f"x{i},y,0\r\n".encode() for i in range(50))
        self.consume(self.upload(data))
        self.assertEqual(len(self.db.items), 51)

    def test_reject_wrong_source(self):
        for args in (dict(bucket="other"), dict(version=None), dict(version="null"),
                     dict(key="out/x.csv"), dict(key="incoming/x.txt")):
            with self.assertRaises(ValueError):
                self.upload(**args)
        self.s3.get_object.assert_not_called()

    def test_poison_jobs_raise(self):
        job = json.loads(self.upload())
        for body in ("{", json.dumps(dict(job, rows=[])), json.dumps(dict(job, job="bad")),
                     json.dumps(dict(job, rows=[ORDER, ORDER]))):
            with self.assertRaises(ValueError):
                self.consume(body)
        self.assertFalse(self.db.items)

    def test_rest_lifecycle(self):
        created = self.api("Post", 201, body=json.dumps(ORDER))
        query = {"id": "app-sample"}
        self.api("Post", 409, body=json.dumps(ORDER))
        self.assertEqual(self.api("Get", 200, query), created)
        self.api("Delete", 200, query)
        self.api("Delete", 404, query)
        self.api("Get", 404, query)

    def test_invalid_requests(self):
        for body in [None, "{", "[]", "{}" * 600, json.dumps(dict(ORDER, amount_cents=True)),
                     json.dumps(dict(ORDER, amount_cents=1.5)), json.dumps(dict(ORDER, extra="x"))]:
            self.api("Post", 400, body=body)
        for query in ({}, {"id": "row-abc"}, {"id": "file-abc"}, {"id": "app-!"}):
            self.api("Delete", 400, query)
        self.api("Get", 400, {"id": "app-1", "cursor": "app-2"})
        self.assertFalse(self.db.items)

    def test_paging(self):
        for i in range(26):
            self.api("Post", 201, body=json.dumps(dict(ORDER, id=str(i))))
        page = self.api("Get", 200)
        self.assertEqual(len(page["items"]), 25)
        last = self.api("Get", 200, {"cursor": page["cursor"]})
        self.assertEqual(len(last["items"]), 1)
        self.assertNotIn("cursor", last)

    def test_api_error_redaction(self):
        self.db.scan = Mock(side_effect=RuntimeError("sensitive-detail"))
        result = self.api("Get", 500)
        self.assertNotIn("sensitive-detail", str(result) + self.logs.getvalue())
