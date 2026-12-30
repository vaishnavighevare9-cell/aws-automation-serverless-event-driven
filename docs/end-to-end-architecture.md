# End-to-end AWS architecture

From stack deployment and EC2 launch to CSV processing, API access, automation and monitoring. This documents the project design, not a claim that every scheduled action or external request was tested.

EC2 is independent: it does not host the API, Lambdas or database. The diagram shows configured paths, not a strict creation order.

## 1. Deployment and EC2 launch

```mermaid
flowchart TD
A["1. Operator: choose region, VPC and subnet"] --> B["2. CloudFormation: execute change set"]
B --> C["3. EC2: t3.micro, Amazon Linux 2023, IMDSv2, encrypted 8 GiB gp3"]
B --> D["Serverless resources: S3, Lambda, SQS, DynamoDB, SNS and API Gateway"]
N["Existing public subnet, VPC and internet gateway route"] -->|"placement"| C
G["Security group: no inbound; outbound TCP 443"] -->|"attached"| C
P["SSM instance profile"] -->|"permissions"| C
C -->|"SSM agent; HTTPS via public IPv4 and IGW"| S["Systems Manager managed node"]
E["EventBridge Scheduler: start 08:00 / stop 18:00 UTC weekdays"] -->|"scoped roles"| C
T["State Manager: Wednesday 14:00 UTC, patch Scan, NoReboot"] -->|"targets"| C
```

The VPC and subnet are existing resources. EC2 launches immediately with an SSM profile using AmazonSSMManagedInstanceCore.

## 2. CSV ingestion and records API

```mermaid
flowchart TD
U["Upload incoming/*.csv"] --> S3["S3: versioned bucket"]
S3 -->|"ObjectCreated event"| I["Lambda Ingest: exact version, validation and HMAC"]
K["Secrets Manager: generated HMAC key"] -->|"read"| I
I -->|"validated job"| Q["SQS Jobs: 180 s visibility"]
Q -->|"batch 1, up to 5 concurrent"| W["Lambda Worker"]
W -->|"transaction: rows and receipt"| DB[("DynamoDB: row-*, file-*, app-*")]
W -->|"summary; then mark receipt sent"| SNS["SNS: no subscription by default"]
I -.->|"async retries exhausted"| F["UploadFailures: original S3 event"]
Q -.->|"4 receives"| DLQ["WorkerDLQ: failed job"]
W -->|"update receipt"| DB
Client["IAM-authorized client: SigV4"] --> API["API Gateway REST /demo/records"]
API --> H["Lambda proxy handlers: GET, POST, DELETE"] --> DB
```

**Input:** UTF-8 CSV, headers `id,category,amount_cents`, 1–50 rows and at most 65,536 bytes. Each S3 version is a new job.

**Processing:** Ingest queues the validated rows. Worker transactionally writes rows and a receipt, publishes a summary, then marks the receipt sent.

**Retries:** A receipt prevents duplicate writes, but SNS summaries can duplicate. Consumers should deduplicate by receipt ID.

**Recovery:** Correct the file or permissions and upload a new version for UploadFailures. Never send raw S3 events to Jobs.

**API:** GET reads or scans; POST and DELETE operate on `app-` items only. All deployed methods require AWS_IAM.

## 3. Monitoring and evidence

CloudWatch monitors Lambda errors and throttles, SQS backlog and failures, and API 5XX errors. Alarms send actions to the shared SNS topic.

The demo showed CREATE_COMPLETE, three imported rows and a receipt, EC2 running and SSM Online. Console API tests bypass authorization.

Scheduled start/stop, a successful patch scan, signed external API access and SNS subscriber delivery were not verified. Alarm action warnings remain unexplained.

[README: deployment, costs, cleanup and screenshots](../README.md) · [Template](../template.json) · [Overview diagram](architecture.svg)

## Connection map

**Deployment:** Operator → CloudFormation → EC2 + serverless resources + Scheduler, State Manager and CloudWatch.

**EC2:** Existing VPC/subnet + security group + instance profile → EC2 → SSM agent over HTTPS → Systems Manager. Scheduler controls power; State Manager targets a scan.

**Data:** S3 ObjectCreated → Ingest + Secrets Manager → SQS Jobs → Worker → DynamoDB and SNS. Failures go to the two queues.

**API:** Signed client → API Gateway → GET, POST or DELETE Lambda → the same DynamoDB table.
