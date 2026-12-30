# Verification record

[Project guide](README.md) · [Evidence gallery](README.md#screenshot-gallery) · [Template](template.json)

## Scope and evidence

The earlier deployment is documented by 13 supplied console images and the operator's report. The stack overview shows `CREATE_COMPLETE`. The upload size and three category/amount pairs agree with [orders.csv](samples/orders.csv). The fourth item is the receipt. The operator confirmed the sample flow and the DELETE console test. There is no separate DELETE result screenshot.

The API Gateway console tests bypass authorization. GET 200 and POST 201 establish integration responses in that context. The EC2 running state and Systems Manager Online status are point-in-time observations. The captures cannot establish that the current template is identical to the deployed revision or that resources still exist.

No credentials, AWS or GitHub connections, installations, downloads or changes to the source directories were needed for this review. The source README and earlier verification narrative were rewritten for this package. The implementation, template, sample, tests and Git attributes were preserved.

## Offline verification

From the repository root, the existing suite ran with Python 3.12.14, site initialization disabled and bytecode writes disabled.

```sh
python -E -S -B -m unittest discover -s tests -v
```

| Suite | Result | What it exercised |
| --- | --- | --- |
| [Handlers](tests/test_handlers.py) | 13 passed | The template's embedded Python with fake service clients. Sample import, version handling, duplicate events, fingerprint changes, failed writes, publication retries, malformed inputs, limits, CRUD, pagination and sanitized API errors. |
| [Template](tests/test_template.py) | 15 passed | Byte-for-byte regeneration, 51,200-byte guard, compilation of all five handlers, reference graph, dependencies, API permissions, upload and secret scope, failure paths, alarms, launch configuration, schedule roles and scan settings. |

The JSON is **49,604 bytes**. Rebuilding in memory exercises the builder without overwriting the checked-in file. Fake clients cannot evaluate IAM or reproduce the consistency, timing and failure modes of AWS services. No live deployment, service-side validation, pricing lookup or cleanup took place.

### Package checks

- The 31-file allowlist consists of 13 unchanged project files, 13 sanitized PNGs, two Markdown files, two diagram files and a Git ignore file. SHA-256 comparisons matched the originals for all seven source modules, both test files, the builder, template, sample and Git attributes.
- All 58 Markdown link and image references resolved locally, including 10 heading links and 14 image embeds. The check used case-sensitive path components.
- The scan covered all 18 text files. Manual inspection resolved 18 pattern matches as long test identifiers, the public AMI parameter, dummy values and runtime calls to Secrets Manager. The PNGs underwent the separate review below.

### Diagram cross-check

The [SVG](docs/architecture.svg) is a hand-laid-out overview. The [Mermaid file](docs/architecture.mmd) represents the same paths with grouped nodes. Both describe configuration. IAM resources, deployment snapshots and individual alarms are summarized.

| Drawn relationship | Source of truth |
| --- | --- |
| API Gateway → three Lambda functions → `Data` | `Rest`, `Records`, `Stage`, the three method integrations, handler environments and execution policies. `Get` reads the table. `Post` and `Delete` can mutate only `app-*` keys. |
| `Uploads` → `Ingest` ← `FingerprintKey` | The S3 event filter and versioned read, generated secret, role statement and [Ingest handler](src/ingest.py). The key arrow denotes retrieval by Ingest. |
| `Ingest` → `Jobs` → `Worker` → `Data` | Queue environment, `Consume` mapping and [Worker transaction](src/worker.py). Batch size is one and maximum concurrency is five. |
| `Ingest` → `UploadFailures` and `Jobs` → `WorkerDLQ` | Lambda `DeadLetterConfig` and SQS `RedrivePolicy` respectively. These are distinct failure payloads. |
| `Worker` and CloudWatch → `Notifications` | Worker publish call and topic reference, 15 alarm actions and `AlarmPublishing`. No subscription resource is declared. |
| Two schedules → `DemoInstance` ← `PatchScan` | Scheduler EC2 SDK targets, instance input, scoped roles and the separate SSM association target. Only the schedules control power. |

The SVG passed XML parsing and was rendered and visually checked offline. A text check matched all 13 Mermaid connections to the expected architecture. No Mermaid renderer was used.

## Redaction audit

Each original was reviewed before export. Each output was inspected again. The exporter cropped the original, replaced sensitive regions with a solid color and wrote a new opaque RGB PNG. It retained only image headers, pixel data and the end marker. No layers, transparency, text chunks, thumbnails or source captures are bundled.

All **7,002,442** exported pixels were checked against their source crop with **46** solid rectangles covering **494,281** pixels. All pixels outside the rectangles matched. Console account and identity bars were cropped wherever present. The counts below exclude crops.

| Image | Masks | Material removed by cropping or masking |
| --- | ---: | --- |
| 01 · S3 | 2 | Bucket breadcrumb, account-bearing name and destination URI |
| 02 · CloudFormation | 1 | Stack name, change-set banner, identifiers, stack ARN and times |
| 03 · DynamoDB | 7 | Table selectors, table name, item keys, job digest and timestamps |
| 04 · EC2 | 2 | Instance name and ID, zone, DNS, IP and adjacent network columns |
| 05 · API GET | 10 | API identity, item and receipt IDs, fingerprint, timestamp, trace headers and execution log |
| 06 · API POST | 1 | Application ID and response trace headers |
| 07 · Lambda | 6 | Physical function names and refresh timestamp |
| 08 · SQS | 6 | All queue names and creation times |
| 09 · Systems Manager | 3 | Node ID, name, refresh time, agent version and image ID |
| 10 · SNS | 2 | Topic name and ARN |
| 11 · Scheduler | 4 | Schedule and group names, generated suffixes and modification times |
| 12 · CloudWatch | 1 | Entire alarm-name column and update timestamps. Action warnings remain visible. |
| 13 · Secrets Manager | 1 | Physical secret name and dates. No value was visible in the source. |

The package audit checked file types and text for credential patterns, private keys, token assignments, account numbers, deployed resource IDs, concrete endpoints, personal paths and log exports. No actual credentials or deployment identifiers were found. The source intentionally includes CloudFormation substitutions, service principals, the public AMI parameter, a generic IPv4 default route and fake test values. A pattern scan and visual review cannot guarantee detection of every possible secret.

## Troubleshooting

| Symptom | Check first |
| --- | --- |
| No event after upload | Match the case-sensitive prefix and suffix, object version, notification and invoke policy. Try a fresh version after configuration has propagated. |
| Ingest errors | Check the file shape and size, matching object version and key access. Inspect `UploadFailures` privately. |
| DynamoDB write failure | Check table references, key prefixes and the conditional receipt. Inspect existing receipts before replay. |
| Queue age rising | Inspect `Consume`, concurrency, worker errors and pending receipts. Correct the cause before authorizing a redrive. |
| REST failure | For 403, check the signed Region, method ARN and caller permissions. For 5XX, inspect integration settings and handler logs. A handled 500 may leave Lambda Errors unchanged. |
| Missed power or maintenance window | Check timezone, group, role trust, project tag, target, EC2 state history and Scheduler errors. For scans, inspect SSM connectivity, repository access and association target history. |

## Still unverified

- External signed API access and rejection of unauthorized callers.
- Subscriber receipt, alarm action delivery and the cause of the visible warnings.
- Actual start and stop executions, scan completion and patch compliance.
- Real failure retries, dead-letter recovery, deletion and final billing.
