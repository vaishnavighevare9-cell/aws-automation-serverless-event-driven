"""Assemble a self-contained CloudFormation template. Standard library only."""
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src"
LIMIT = 51200
API = ("Get", "Post", "Delete")


def ref(name):
    return {"Ref": name}


def attr(name, field="Arn"):
    return {"Fn::GetAtt": [name, field]}


def sub(text):
    return {"Fn::Sub": text}


def inline(name):
    parts = []
    if name in API:
        parts.append("http_common")
    if name in ("Post", "Ingest", "Worker"):
        parts.append("validation")
    parts.append(name.lower())
    source = "\n\n".join((SRC / (part + ".py")).read_text(encoding="utf8").rstrip()
                         for part in parts) + "\n"
    return source.replace("from validation import validate\n", "")


def grant(actions, resource, **extra):
    return dict(Effect="Allow", Action=actions, Resource=resource, **extra)


def build():
    resources = {}
    outputs = {}

    def add(name, kind, properties, **options):
        resources[name] = dict(Type="AWS::" + kind, Properties=properties, **options)

    def output(name, value, **options):
        outputs[name] = dict(Value=value, **options)

    def role(name, service, statements, trust=None, **options):
        assume = {"Effect": "Allow", "Principal": {"Service": service},
                  "Action": "sts:AssumeRole"}
        if trust:
            assume["Condition"] = trust
        add(name, "IAM::Role", {
            "AssumeRolePolicyDocument": {"Version": "2012-10-17", "Statement": [assume]},
            "Policies": [{"PolicyName": "ProjectAccess", "PolicyDocument": {
                "Version": "2012-10-17", "Statement": statements}}]}, **options)

    bucket = sub("${ProjectName}-${AWS::AccountId}-${AWS::Region}-files")
    prefix = "arn:${AWS::Partition}:"
    bucket_arn = prefix + "s3:::${ProjectName}-${AWS::AccountId}-${AWS::Region}-files"
    regional = ":${AWS::Region}:${AWS::AccountId}:"
    queue_arn = sub(prefix + "sqs" + regional + "${ProjectName}-jobs")
    table = attr("Data")
    topic = ref("Notifications")
    add("Data", "DynamoDB::Table", {
        "BillingMode": "PAY_PER_REQUEST", "AttributeDefinitions": [
            {"AttributeName": "id", "AttributeType": "S"}],
        "KeySchema": [{"AttributeName": "id", "KeyType": "HASH"}]})
    add("FingerprintKey", "SecretsManager::Secret", {
        "Description": "Per-stack key for CSV content fingerprints",
        "GenerateSecretString": {"PasswordLength": 48, "ExcludePunctuation": True}})
    add("Notifications", "SNS::Topic", {"DisplayName": "CSV processing"})
    for name in ("WorkerDLQ", "UploadFailures"):
        policy = ({"redrivePermission": "byQueue", "sourceQueueArns": [queue_arn]}
                  if name == "WorkerDLQ" else {"redrivePermission": "denyAll"})
        add(name, "SQS::Queue", {"MessageRetentionPeriod": 1209600,
                                 "SqsManagedSseEnabled": True, "RedriveAllowPolicy": policy})
    add("Jobs", "SQS::Queue", {
        "QueueName": sub("${ProjectName}-jobs"), "SqsManagedSseEnabled": True,
        "MessageRetentionPeriod": 345600, "VisibilityTimeout": 180,
        "RedrivePolicy": {"deadLetterTargetArn": attr("WorkerDLQ"), "maxReceiveCount": 4}})

    def function(name, env, permissions, **more):
        function_name = "${ProjectName}-" + name.lower()
        logs = name + "Logs"
        add(logs, "Logs::LogGroup", {"LogGroupName": sub("/aws/lambda/" + function_name),
                                     "RetentionInDays": 14})
        # LogGroup.Arn includes the trailing :* for streams.
        role(name + "Role", "lambda.amazonaws.com", [
            grant(["logs:CreateLogStream", "logs:PutLogEvents"], attr(logs)), *permissions])
        add(name, "Lambda::Function", {
            "FunctionName": sub(function_name), "Role": attr(name + "Role"),
            "Runtime": "python3.12", "Handler": "index.handler",
            "Timeout": 25, "MemorySize": 256, "Environment": {"Variables": env},
            "Code": {"ZipFile": inline(name)}, **more})

    function("Ingest", {"BUCKET": bucket, "SECRET": ref("FingerprintKey"), "QUEUE": ref("Jobs")}, [
        grant("s3:GetObjectVersion", sub(bucket_arn + "/incoming/*.csv")),
        grant("secretsmanager:GetSecretValue", ref("FingerprintKey")),
        grant("sqs:SendMessage", [attr("Jobs"), attr("UploadFailures")])],
        DeadLetterConfig={"TargetArn": attr("UploadFailures")})
    add("AllowUpload", "Lambda::Permission", {
        "Action": "lambda:InvokeFunction", "FunctionName": ref("Ingest"),
        "Principal": "s3.amazonaws.com", "SourceAccount": ref("AWS::AccountId"),
        "SourceArn": sub(bucket_arn)})
    add("Uploads", "S3::Bucket", {
        "BucketName": bucket,
        "VersioningConfiguration": {"Status": "Enabled"},
        "BucketEncryption": {"ServerSideEncryptionConfiguration": [
            {"ServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]},
        "PublicAccessBlockConfiguration": dict(BlockPublicAcls=True, IgnorePublicAcls=True,
                                               BlockPublicPolicy=True, RestrictPublicBuckets=True),
        "OwnershipControls": {"Rules": [{"ObjectOwnership": "BucketOwnerEnforced"}]},
        "NotificationConfiguration": {"LambdaConfigurations": [{
            "Event": "s3:ObjectCreated:*", "Function": attr("Ingest"),
            "Filter": {"S3Key": {"Rules": [{"Name": "prefix", "Value": "incoming/"},
                                           {"Name": "suffix", "Value": ".csv"}]}}}]}},
        DependsOn="AllowUpload")
    add("RequireTLS", "S3::BucketPolicy", {"Bucket": ref("Uploads"), "PolicyDocument": {
        "Version": "2012-10-17", "Statement": [{
            "Sid": "DenyInsecureTransport", "Effect": "Deny", "Principal": "*",
            "Action": "s3:*", "Resource": [attr("Uploads"), sub(bucket_arn + "/*")],
            "Condition": {"Bool": {"aws:SecureTransport": "false"}}}]}})

    def keys(*patterns):
        return {"ForAllValues:StringLike": {"dynamodb:LeadingKeys": list(patterns)},
                "Null": {"dynamodb:LeadingKeys": "false"}}

    function("Worker", {"TABLE": ref("Data"), "TOPIC": topic}, [
        grant(["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes"], attr("Jobs")),
        grant(["dynamodb:GetItem", "dynamodb:UpdateItem"], table, Condition=keys("file-*")),
        grant("dynamodb:PutItem", table, Condition=keys("file-*", "row-*")),
        grant("sns:Publish", topic)])
    add("Consume", "Lambda::EventSourceMapping", {
        "EventSourceArn": attr("Jobs"), "FunctionName": ref("Worker"), "BatchSize": 1,
        "ScalingConfig": {"MaximumConcurrency": 5}})

    add("Rest", "ApiGateway::RestApi", {
        "Name": sub("${ProjectName}-records"), "EndpointConfiguration": {"Types": ["EDGE"]}})
    add("Records", "ApiGateway::Resource", {
        "RestApiId": ref("Rest"), "ParentId": attr("Rest", "RootResourceId"), "PathPart": "records"})
    api_arn = prefix + "execute-api" + regional + "${Rest}/"
    for name, statement in zip(API, (
            grant(["dynamodb:GetItem", "dynamodb:Scan"], table),
            grant("dynamodb:PutItem", table, Condition=keys("app-*")),
            grant("dynamodb:DeleteItem", table, Condition=keys("app-*")))):
        function(name, {"TABLE": ref("Data")}, [statement])
        method = name.upper()
        add(name + "Method", "ApiGateway::Method", {
            "RestApiId": ref("Rest"), "ResourceId": ref("Records"), "HttpMethod": method,
            "AuthorizationType": "AWS_IAM", "Integration": {
                "Type": "AWS_PROXY", "IntegrationHttpMethod": "POST",
                "Uri": sub(prefix + "apigateway:${AWS::Region}:lambda:path/2015-03-31/functions/"
                           + "${" + name + ".Arn}/invocations")}})
        add("Allow" + name, "Lambda::Permission", {
            "Action": "lambda:InvokeFunction", "FunctionName": ref(name),
            "Principal": "apigateway.amazonaws.com",
            "SourceArn": sub(api_arn + "*/" + method + "/records")})
        output(name + "InvokeArn", sub(api_arn + "demo/" + method + "/records"))

    methods = [name + "Method" for name in API]
    snapshot = json.dumps([resources[k] for k in ["Rest", "Records", *methods]], sort_keys=True)
    deployment = "Deployment" + hashlib.sha256(snapshot.encode()).hexdigest()[:12]
    add(deployment, "ApiGateway::Deployment", {"RestApiId": ref("Rest")}, DependsOn=methods)
    add("Stage", "ApiGateway::Stage", {
        "StageName": "demo", "RestApiId": ref("Rest"), "DeploymentId": ref(deployment),
        "MethodSettings": [{"HttpMethod": "*", "ResourcePath": "/*",
                            "ThrottlingBurstLimit": 10, "ThrottlingRateLimit": 5.0}]})
    output("RecordsUrl", sub("https://${Rest}.execute-api.${AWS::Region}.${AWS::URLSuffix}/demo/records"))
    for key in ("Uploads", "Data", "Jobs", "WorkerDLQ", "UploadFailures", "Notifications"):
        output(key, ref(key))

    add("AlarmPublishing", "SNS::TopicPolicy", {
        "Topics": [topic], "PolicyDocument": {"Version": "2012-10-17", "Statement": [
            grant("sns:Publish", topic, Principal={"Service": "cloudwatch.amazonaws.com"},
                  Condition={"StringEquals": {"aws:SourceAccount": ref("AWS::AccountId")},
                             "ArnLike": {"aws:SourceArn": sub(prefix + "cloudwatch" + regional
                                                              + "alarm:${ProjectName}-*")}})]}})
    widgets = []
    def monitor(key, namespace, dimension, value, metric, stat="Sum", threshold=1):
        add(key + "Alarm", "CloudWatch::Alarm", {
            "AlarmName": sub("${ProjectName}-" + key), "Namespace": "AWS/" + namespace,
            "MetricName": metric, "Statistic": stat, "Period": 300, "EvaluationPeriods": 1,
            "Threshold": threshold, "ComparisonOperator": "GreaterThanOrEqualToThreshold",
            "TreatMissingData": "notBreaching", "AlarmActions": [topic],
            "Dimensions": [{"Name": dimension, "Value": value}]})

    for name in ("Ingest", "Worker", *API):
        monitor(name, "Lambda", "FunctionName", ref(name), "Errors")
        monitor(name + "Throttle", "Lambda", "FunctionName", ref(name), "Throttles")
        widgets.append({"type": "metric", "width": 12, "height": 6, "properties": {
            "title": name, "region": "${AWS::Region}", "stat": "Sum", "period": 300,
            "metrics": [["AWS/Lambda", metric, "FunctionName", "${" + name + "}"]
                        for metric in ("Invocations", "Errors", "Throttles")]}})
    add("Dashboard", "CloudWatch::Dashboard", {
        "DashboardName": sub("${ProjectName}-${AWS::Region}"),
        "DashboardBody": sub(json.dumps({"widgets": widgets}, separators=(",", ":")))})
    for name in ("WorkerDLQ", "UploadFailures"):
        monitor(name, "SQS", "QueueName", attr(name, "QueueName"),
                "ApproximateNumberOfMessagesVisible", "Maximum")
    monitor("Backlog", "SQS", "QueueName", attr("Jobs", "QueueName"),
            "ApproximateAgeOfOldestMessage", "Maximum", 300)
    monitor("Rest", "ApiGateway", "ApiName", sub("${ProjectName}-records"), "5XXError")
    monitor("LostFailure", "Lambda", "FunctionName", ref("Ingest"), "DeadLetterErrors")

    # The caller picks the existing network. Only the primary ENI gets a public address.
    add("DemoSecurityGroup", "EC2::SecurityGroup", {
        "GroupDescription": "SSM and AL2023 repositories via outbound HTTPS",
        "VpcId": ref("VpcId"),
        "SecurityGroupEgress": [{"IpProtocol": "tcp", "FromPort": 443, "ToPort": 443,
                                 "CidrIp": "0.0.0.0/0"}]})
    add("NodeRole", "IAM::Role", {
        "AssumeRolePolicyDocument": {"Version": "2012-10-17", "Statement": [{
            "Effect": "Allow", "Action": "sts:AssumeRole",
            "Principal": {"Service": "ec2.amazonaws.com"}}]},
        "ManagedPolicyArns": [sub(prefix + "iam::aws:policy/AmazonSSMManagedInstanceCore")]})
    add("NodeProfile", "IAM::InstanceProfile", {"Roles": [ref("NodeRole")]})
    add("NodeLaunch", "EC2::LaunchTemplate", {"LaunchTemplateData": {
        "ImageId": ref("LatestAL2023"), "InstanceType": "t3.micro",
        "CreditSpecification": {"CpuCredits": "standard"},
        "IamInstanceProfile": {"Name": ref("NodeProfile")},
        "MetadataOptions": {"HttpTokens": "required", "HttpEndpoint": "enabled",
                            "HttpPutResponseHopLimit": 1},
        "NetworkInterfaces": [{"DeviceIndex": 0, "AssociatePublicIpAddress": True,
                               "DeleteOnTermination": True, "Groups": [ref("DemoSecurityGroup")],
                               "SubnetId": ref("PublicSubnetId")}],
        "BlockDeviceMappings": [{"DeviceName": "/dev/xvda", "Ebs": {
            "Encrypted": True, "VolumeType": "gp3", "VolumeSize": 8, "DeleteOnTermination": True}}]}})
    add("DemoInstance", "EC2::Instance", {
        "LaunchTemplate": {"LaunchTemplateId": ref("NodeLaunch"),
                           "Version": attr("NodeLaunch", "LatestVersionNumber")},
        "Tags": [{"Key": "Name", "Value": sub("${ProjectName}-demo")},
                 {"Key": "Project", "Value": ref("ProjectName")}]})

    # Each scheduler role can perform one action on this stack's tagged instance.
    add("ScheduleGroup", "Scheduler::ScheduleGroup", {})
    instance = sub(prefix + "ec2" + regional + "instance/${DemoInstance}")
    for verb, hour in (("Start", 8), ("Stop", 18)):
        role(verb + "Role", "scheduler.amazonaws.com", [
            grant("ec2:" + verb + "Instances", instance,
                  Condition={"StringEquals": {"ec2:ResourceTag/Project": ref("ProjectName")}})],
             {"StringEquals": {"aws:SourceAccount": ref("AWS::AccountId")},
              "ArnEquals": {"aws:SourceArn": attr("ScheduleGroup")}})
        add(verb + "Schedule", "Scheduler::Schedule", {
            "GroupName": ref("ScheduleGroup"), "FlexibleTimeWindow": {"Mode": "OFF"},
            "ScheduleExpression": f"cron(0 {hour} ? * MON-FRI *)",
            "ScheduleExpressionTimezone": "UTC", "State": "ENABLED",
            "Target": {"Arn": sub(prefix + "scheduler:::aws-sdk:ec2:" + verb.lower() + "Instances"),
                       "RoleArn": attr(verb + "Role"),
                       "RetryPolicy": {"MaximumRetryAttempts": 1, "MaximumEventAgeInSeconds": 300},
                       "Input": sub('{"InstanceIds":["${DemoInstance}"]}')}})
    add("PatchScan", "SSM::Association", {
        "Name": "AWS-RunPatchBaseline", "ApplyOnlyAtCronInterval": True,
        "ScheduleExpression": "cron(0 14 ? * WED *)",
        "Parameters": {"Operation": ["Scan"], "RebootOption": ["NoReboot"]},
        "Targets": [{"Key": "InstanceIds", "Values": [ref("DemoInstance")]}]})
    for name in ("DemoInstance", "DemoSecurityGroup", "ScheduleGroup", "StartSchedule",
                 "StopSchedule", "PatchScan"):
        output(name + "Id" if name in ("DemoInstance", "DemoSecurityGroup", "PatchScan")
               else name + "Name", ref(name))
    output("ResolvedAmi", ref("LatestAL2023"))

    ami = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64"
    return {
        "AWSTemplateFormatVersion": "2010-09-09",
        "Description": "Project 3 - CSV processing, IAM REST API and scheduled SSM-managed EC2",
        "Parameters": {
            "ProjectName": {"Type": "String", "Default": "skydive-p3",
                            "AllowedPattern": "[a-z][a-z0-9-]{2,19}"},
            "VpcId": {"Type": "AWS::EC2::VPC::Id", "Description": "Existing VPC with DNS enabled"},
            "PublicSubnetId": {"Type": "AWS::EC2::Subnet::Id",
                               "Description": "IPv4 subnet with 0.0.0.0/0 to an internet gateway"},
            "LatestAL2023": {"Type": "AWS::SSM::Parameter::Value<AWS::EC2::Image::Id>",
                             "Default": ami, "AllowedValues": [ami]}},
        "Rules": {"SubnetInVpc": {"Assertions": [{
            "Assert": {"Fn::Equals": [{"Fn::ValueOf": ["PublicSubnetId", "VpcId"]}, ref("VpcId")]},
            "AssertDescription": "Select a public subnet in the selected VPC."}]}},
        "Resources": resources, "Outputs": outputs}


def render():
    data = (json.dumps(build(), indent=1, separators=(",", ":")) + "\n").encode()
    if len(data) > LIMIT:
        raise ValueError(f"Console template exceeds {LIMIT} bytes")
    return data


if __name__ == "__main__":
    payload = render()
    (ROOT / "template.json").write_bytes(payload)
    print(f"template.json: {len(payload)} bytes")
