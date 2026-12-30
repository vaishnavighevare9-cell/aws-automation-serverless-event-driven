# AWS Serverless Automation & Event-Driven CSV Pipeline

An AWS practical project combining a versioned S3-to-DynamoDB CSV processing pipeline, an IAM-authenticated REST API, and scheduled EC2 maintenance automation. Uploading a small CSV to S3 triggers two Lambda functions that validate, fingerprint, queue, and transactionally store each row along with a processing receipt.

- [End-to-end architecture walkthrough](docs/end-to-end-architecture.md)
- Quick jump: [Architecture](#architecture) · [Offline tests](#offline-tests) · [Deployment](#deployment) · [Costs](#costs) · [Cleanup](#cleanup) · [Screenshot gallery](#screenshot-gallery)

## Highlights & observed demo results

| Evidence | Result | Limit |
| --- | --- | --- |
| CloudFormation and import | The stack reached `CREATE_COMPLETE`. The 87-byte sample yielded three rows and one receipt with `rows=3` and `notification=sent`. | The receipt records the worker's publish step. Subscriber delivery remains unverified. |
| API Gateway console | GET returned **200** and POST returned **201**. The operator also reported a DELETE console test. | There is no DELETE result image. All three console tests bypass authorization. Signed external requests and IAM denials remain unverified. |
| EC2 and Systems Manager | A `t3.micro` was running with 3/3 checks passed. The managed node showed **Online**. | Two enabled schedules were visible. No execution history establishes a scheduled start, stop or successful patch scan. |
| CloudWatch | The console counted 15 alarms. Visible rows showed **OK** with action warnings. | The cause of the warnings and delivery of alarm notifications are unknown. |

These snapshots reflect a prior reference deployment and the operator notes for that run. See the [verification record](REVIEW.md) for details on the offline checks performed against the files in this repository. No live AWS environment was queried when preparing this repo.

## Architecture

![The IAM records API and the S3 import pipeline share DynamoDB. Two failure queues handle different payloads. Worker summaries and alarm actions target SNS. Scheduler and State Manager target a separate EC2 instance.](docs/architecture.svg)

[Open full-size SVG](docs/architecture.svg) · [Edit Mermaid source](docs/architecture.mmd) · [Inspect the CloudFormation template](template.json)

The diagram shows configured paths. The template defines **63 resources** and **17 outputs**. Names like `Uploads` and `Data` are template logical IDs. The supplied VPC and subnet sit outside the stack.

### 1. Records API

The edge-optimized REST API routes `/demo/records` to three Lambda proxy integrations. Every method uses `AWS_IAM`. The shared table has one string partition key, `id`. The API can read all three key families. Only `app-` keys can be created or deleted through the API.

| Request relative to `RecordsUrl` | Expected handler behavior |
| --- | --- |
| `GET` | Returns `items`, up to 25 at a time. Pass the optional returned `cursor` as `?cursor=…` for the next page. |
| `GET ?id=app-demo` | Returns one item or 404. Also accepts `row-` and `file-` IDs. Use either `id` or `cursor`. |
| `POST` with `{"id":"demo","category":"books","amount_cents":1599}` | Creates `app-demo` and returns 201. A duplicate returns 409. |
| `DELETE ?id=app-demo` | Returns 200 for a deleted item and 404 if missing. Imported keys return 400. |

POST takes a JSON object with exactly the three fields above, in a non-base64 body of at most 1,024 characters. Invalid requests return 400. The [shared wrapper](src/http_common.py) returns a generic 500 on unexpected exceptions. The stage sets best-effort limits of 5 requests per second with a burst of 10.

### 2. File processing

1. **Trigger.** A versioned `ObjectCreated:*` event for `incoming/*.csv` invokes [Ingest](src/ingest.py). It checks the bucket, decodes the key and fetches the exact version. The job ID is a SHA-256 digest of the serialized bucket, key and version. Uploading the same bytes as another version makes a new job.
2. **Validate.** Use UTF-8 with optional BOM, at most 65,536 bytes and 1–50 rows. The header must be `id,category,amount_cents` in that order. IDs must be unique within a file. Both `id` and `category` accept 1–32 ASCII letters, digits, underscores or hyphens. CSV cents use 1–9 decimal digits. The [shared validator](src/validation.py) requires an integer from 0 through 999,999,999 after parsing.
3. **Queue.** Ingest reads a generated key from Secrets Manager and computes an HMAC-SHA256 fingerprint of the raw bytes. The `Jobs` message contains the job ID, fingerprint and rows. The event source mapping passes one message per invocation with maximum concurrency five.
4. **Commit.** [Worker](src/worker.py) checks the receipt and conditionally writes `file-<job>` and all `row-<job>-<id>` items in one DynamoDB transaction. A committed receipt guards against duplicate writes. The worker publishes a receipt ID and row count to SNS, then updates `pending` to `sent`.
5. **Recover.** A pending receipt permits another publish attempt. Concurrent deliveries or a crash after publishing can duplicate summaries. Consumers should deduplicate by receipt ID. The template creates no subscription.

| Failure path | Contents and recovery |
| --- | --- |
| `Ingest → UploadFailures` | Exhausted asynchronous invocations can leave the original S3 event here. Correct the file or permissions and upload a new version. Never send these raw events to `Jobs`. |
| `Jobs → WorkerDLQ` | Queue redrive uses `maxReceiveCount=4`. Inspect the job and receipt before replaying a valid message. `Jobs` has 180-second visibility and four-day retention. Both failure queues retain messages for 14 days. |

### 3. Independent EC2 automation

| UTC schedule | Configured target |
| --- | --- |
| Monday–Friday, 08:00 | EventBridge Scheduler calls `StartInstances`. |
| Wednesday, 14:00 | Systems Manager State Manager targets the same instance with `AWS-RunPatchBaseline`, `Scan` and `NoReboot`. It waits for the cron interval and installs no patches. |
| Monday–Friday, 18:00 | EventBridge Scheduler calls `StopInstances`. |

Each power action has its own role scoped to the instance and its project tag. The EC2 profile uses `AmazonSSMManagedInstanceCore`. The application does not depend on this host. Check Scheduler activity and matching instance state changes separately from the association's target execution history and compliance timestamp.

## Project structure

| Path | Purpose |
| --- | --- |
| [build.py](build.py) · [template.json](template.json) | Infrastructure builder and deployable JSON with five inline Python handlers |
| [src/](src/) | [Ingest](src/ingest.py), [Worker](src/worker.py), [Get](src/get.py), [Post](src/post.py), [Delete](src/delete.py) and shared helpers |
| [samples/orders.csv](samples/orders.csv) | Three synthetic orders for books, office supplies and travel |
| [tests/test_handlers.py](tests/test_handlers.py) · [tests/test_template.py](tests/test_template.py) | Fake-client handler tests and infrastructure checks |
| [docs/](docs/) · [REVIEW.md](REVIEW.md) | Two architecture formats, [redacted evidence](docs/screenshots/) and verification notes |

## Offline tests

Use Python 3.12 from the repository root. The tests inject fake clients before executing the embedded code. No SDK installation, network or AWS configuration is needed.

```sh
python -E -S -B -m unittest discover -s tests -v
```

The local review passed **28 tests**. The suite compares `build.render()` with the checked-in template byte for byte and compiles the five handlers. After editing the builder or source, run `python -B build.py` to overwrite the generated JSON, then rerun the tests. Running the source snippets individually skips the builder's shared code assembly.

## Deployment

Use these steps only for a future authorized sandbox deployment. Review [costs](#costs) first. The instance, schedules and association are unconditional.

1. Choose a Region and Availability Zone supporting the template's services and instance type. Use a deployment identity authorized to provision resources, create and pass the IAM roles, configure resource policies and resolve the public AMI parameter.
2. In CloudFormation, create a stack using [template.json](template.json). The Lambda source is embedded. Supply a stack name and review the four parameters below.
3. Acknowledge IAM resource creation, inspect the change set and proceed only if the resources and permissions match the intended sandbox. Follow stack events through `CREATE_COMPLETE`. Keep physical output values private.
4. Upload [orders.csv](samples/orders.csv) as `incoming/orders.csv` in the bucket identified by `Uploads`. In `Data` look for a new receipt and three rows matching 1,599, 2,490 and 7,500 cents. A queue can drain before a console refresh.
5. For an external API test, grant a separate temporary identity `execute-api:Invoke` on only the needed `GetInvokeArn`, `PostInvokeArn` or `DeleteInvokeArn` outputs. Use an approved SigV4 client with service `execute-api`, the deployment Region and `RecordsUrl`. Check allowed and denied requests separately. The stack grants no client permissions.
6. Compare `DemoInstanceId` with the managed node, both schedule targets and the association identified by `PatchScanId`. Check the actual execution records before drawing conclusions about automation.

| Parameter | Selection |
| --- | --- |
| `ProjectName` | Choose a unique 3–20 character prefix matching `[a-z][a-z0-9-]{2,19}`. It contributes to physical names. |
| `VpcId` | Existing VPC with DNS enabled. |
| `PublicSubnetId` | Existing IPv4 subnet in that VPC with a free address, internet gateway route and network ACLs permitting HTTPS and return traffic. The template checks VPC membership only. |
| `LatestAL2023` | Leave the fixed public SSM parameter for the latest regional Amazon Linux 2023 x86-64 image. Review possible replacements on updates. |

## Security & operational notes

- S3 blocks public access, enforces bucket ownership, uses SSE-S3 and denies insecure transport. Restrict upload permissions to the intended prefix. Only the Ingest role among the stack roles has `GetSecretValue` for the generated key.
- SQS uses managed encryption. Jobs and failure queues can contain rows or upload metadata. The worker validates message structure and trusts the sender for the fingerprint. Restrict queue writers. The SNS topic has no explicit encryption setting.
- The API has a public endpoint. GET performs strongly consistent reads and can scan every item, including receipt tags. There is no per-user isolation. Code and IAM both restrict POST and DELETE to application keys. Use synthetic data only.
- EC2 has a public IPv4 address, no inbound security group rules, required IMDSv2 and an encrypted 8 GiB gp3 disk. Outbound TCP 443 permits any IPv4 destination. Review the managed SSM policy and limit who can initiate sessions or commands.
- Five Lambda log groups retain data for 14 days. The dashboard charts invocations, errors and throttles. Fifteen five-minute alarms target the same SNS topic for Lambda errors, throttles, failed dead-letter sends, visible failure messages, oldest job age and API 5XX responses. Missing data is treated as non-breaching. Investigate the [visible action warnings](docs/screenshots/12-CloudWatch-alarms.png) before relying on notifications.

See the [troubleshooting table](REVIEW.md#troubleshooting) for failure checks. Keep console captures, response headers, stack outputs and raw logs private.

## Costs

The intended schedule covers **50 running hours per full week** if all transitions occur on time. Creation starts the instance immediately. A late Friday launch or missed stop can leave it running over the weekend. Budget for compute, public IPv4 and storage. The root disk persists while stopped.

Also allow for every S3 version, Secrets Manager storage and reads, CloudWatch logs, alarms and dashboard, Lambda, SQS, DynamoDB transactions and scans, API Gateway, SNS, scheduling, applicable Systems Manager usage and data transfer. Check regional pricing and budget alerts before deploying. No free-tier assumption is built in.

## Cleanup

1. Stop new uploads and API traffic. Check pending jobs, both failure queues and receipts. Preserve only authorized data before deleting this disposable stack.
2. Remove separately granted API access and any test subscriptions. Empty the stack's upload bucket, including **all versions and delete markers**. Abort incomplete multipart uploads.
3. Delete the CloudFormation stack and wait for `DELETE_COMPLETE`. For `DELETE_FAILED`, inspect the failing resource in Events, resolve its dependency and retry. The stack has no retention policy for the application data or secret.
4. Confirm removal of schedules, association, instance, disk, public address, profile, roles, security group, application resources and monitoring. Check any separately staged template copies and later billing. Leave the existing network and shared AWS resources intact.

## Screenshot gallery

These 13 cropped PNGs retain the original console pixels outside solid masks. Expand a group to inspect the evidence. The [review record](REVIEW.md#redaction-audit) lists the removals.

<details>
<summary><strong>01–03 · Upload, stack and table</strong></summary>

**01 · S3 upload** — One 87-byte `orders.csv` upload succeeded under `incoming/`.

![Redacted S3 upload console evidence](docs/screenshots/01-S3-upload.png)

**02 · CloudFormation** — The overview shows `CREATE_COMPLETE` and the stack description.

![Redacted CloudFormation console evidence](docs/screenshots/02-CloudFormation-complete.png)

**03 · DynamoDB** — Four items were returned. The three categories and amounts match the sample. The receipt shows `sent` and a row count of three.

![Redacted DynamoDB console evidence](docs/screenshots/03-DynamoDB-processed.png)

</details>

<details>
<summary><strong>04–06 · Instance and API console tests</strong></summary>

**04 · EC2** — One `t3.micro` was running with three of three checks passed.

![Redacted EC2 console evidence](docs/screenshots/04-EC2-running.png)

**05 · API Gateway GET** — The `/records` console test returned 200 with sample data and a receipt. Authorization was bypassed.

![Redacted API Gateway GET console evidence](docs/screenshots/05-API-GET-console-test.png)

**06 · API Gateway POST** — The console returned 201 for a books record worth 1,599 cents. Authorization was bypassed.

![Redacted API Gateway POST console evidence](docs/screenshots/06-API-POST-console-test.png)

</details>

<details>
<summary><strong>07–10 · Functions, queues, managed node and topic</strong></summary>

**07 · Lambda** — Five ZIP functions list Python 3.12. The inventory alone gives no invocation history.

![Redacted Lambda console evidence](docs/screenshots/07-Lambda-functions.png)

**08 · SQS** — Three standard queues show SSE-SQS and zero messages available or in flight at capture time.

![Redacted SQS console evidence](docs/screenshots/08-SQS-queues.png)

**09 · Systems Manager** — One running Linux EC2 node shows an Online ping status. No patch execution result is shown.

![Redacted Systems Manager console evidence](docs/screenshots/09-SSM-managed-node-online.png)

**10 · SNS** — One standard topic is listed. This view provides no subscriber delivery evidence.

![Redacted SNS console evidence](docs/screenshots/10-SNS-topic.png)

</details>

<details>
<summary><strong>11–13 · Schedules, alarms and secret metadata</strong></summary>

**11 · EventBridge Scheduler** — Two enabled schedules target EC2 start and stop operations. Their execution history is absent.

![Redacted EventBridge Scheduler console evidence](docs/screenshots/11-EventBridge-schedules.png)

**12 · CloudWatch** — The console counts 15 alarms. The visible rows show OK and action warnings. The warnings need separate investigation.

![Redacted CloudWatch console evidence](docs/screenshots/12-CloudWatch-alarms.png)

**13 · Secrets Manager** — The description identifies a CSV fingerprint key. The capture shows metadata only.

![Redacted Secrets Manager console evidence](docs/screenshots/13-Secrets-Manager-metadata.png)

</details>
