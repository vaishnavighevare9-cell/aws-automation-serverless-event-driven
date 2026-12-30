"""Local invariants for this stack. This is not a CloudFormation schema validator."""
import graphlib
import json
import re
import unittest

import build

RAW = (build.ROOT / "template.json").read_bytes()
DOC = json.loads(RAW)
RES = DOC["Resources"]


def props(name):
    return RES[name]["Properties"]


def resources(kind):
    return {key for key, res in RES.items() if res["Type"] == "AWS::" + kind}


def statements(name):
    return props(name + "Role")["Policies"][0]["PolicyDocument"]["Statement"]


def references(x):
    if isinstance(x, dict):
        if "Ref" in x:
            yield x["Ref"]
        if "Fn::GetAtt" in x:
            yield x["Fn::GetAtt"][0]
        if "Fn::Sub" in x:
            for var in re.findall(r"\$\{([^}]+)\}", x["Fn::Sub"]):
                yield var.split(".")[0]
        for value in x.values():
            yield from references(value)
    elif isinstance(x, list):
        for item in x:
            yield from references(item)


class Template(unittest.TestCase):
    def test_reproducible_and_inline(self):
        self.assertEqual(RAW, build.render())
        self.assertLessEqual(len(RAW), 51200)
        self.assertEqual(resources("Lambda::Function"), {"Get", "Post", "Delete", "Ingest", "Worker"})
        for name in resources("Lambda::Function"):
            fn = props(name)
            self.assertEqual(fn["Handler"], "index.handler")
            compile(fn["Code"]["ZipFile"], name, "exec")

    def test_references_and_cycles(self):
        external = set(DOC["Parameters"]) | {"AWS::Region", "AWS::Partition", "AWS::AccountId",
                                            "AWS::URLSuffix"}
        self.assertFalse(set(references(DOC)) - external - set(RES))
        graph = {}
        for name, resource in RES.items():
            deps = resource.get("DependsOn", [])
            deps = [deps] if isinstance(deps, str) else deps
            self.assertTrue(set(deps) <= set(RES))
            graph[name] = set(deps) | (set(references(resource)) - external)
        self.assertEqual(set(graphlib.TopologicalSorter(graph).static_order()), set(RES))

    def test_api_requires_iam_and_scoped_invoke(self):
        self.assertEqual(resources("ApiGateway::Method"), {name + "Method" for name in build.API})
        for name in build.API:
            method = props(name + "Method")
            self.assertEqual(method["AuthorizationType"], "AWS_IAM")
            self.assertEqual(method["Integration"]["Type"], "AWS_PROXY")
            self.assertIn(name + ".Arn", method["Integration"]["Uri"]["Fn::Sub"])
            self.assertTrue(props("Allow" + name)["SourceArn"]["Fn::Sub"].endswith(
                "${Rest}/*/" + name.upper() + "/records"))
        for name in ("Post", "Delete"):
            self.assertEqual(statements(name)[1]["Condition"]["ForAllValues:StringLike"]
                             ["dynamodb:LeadingKeys"], ["app-*"])

    def test_upload_and_secret_boundary(self):
        bucket = props("Uploads")
        self.assertEqual(bucket["VersioningConfiguration"]["Status"], "Enabled")
        self.assertTrue(all(bucket["PublicAccessBlockConfiguration"].values()))
        cfg = bucket["NotificationConfiguration"]["LambdaConfigurations"][0]
        self.assertEqual(cfg["Function"], build.attr("Ingest"))
        self.assertEqual({rule["Name"]: rule["Value"] for rule in cfg["Filter"]["S3Key"]["Rules"]},
                         {"prefix": "incoming/", "suffix": ".csv"})
        self.assertEqual(props("AllowUpload")["SourceAccount"], build.ref("AWS::AccountId"))
        self.assertEqual(RES["Uploads"]["DependsOn"], "AllowUpload")
        self.assertIn("GenerateSecretString", props("FingerprintKey"))
        self.assertNotIn("FingerprintKey", set(references(DOC["Outputs"])))
        readers = {n for n in resources("IAM::Role") if "GetSecretValue" in str(props(n))}
        self.assertEqual(readers, {"IngestRole"})

    def test_no_wildcard_grants(self):
        # NodeRole is verified separately because it uses a managed policy.
        for role in resources("IAM::Role") - {"NodeRole"}:
            for statement in props(role)["Policies"][0]["PolicyDocument"]["Statement"]:
                self.assertNotIn("*", str(statement["Action"]))
                self.assertNotEqual(statement["Resource"], "*")
                self.assertTrue(set(references(statement["Resource"])))
        self.assertEqual(statements("Worker")[-1]["Resource"], build.ref("Notifications"))
        self.assertIn("/incoming/*.csv", statements("Ingest")[1]["Resource"]["Fn::Sub"])

    def test_retry_and_failure_routes(self):
        self.assertEqual(props("Ingest")["DeadLetterConfig"]["TargetArn"], build.attr("UploadFailures"))
        self.assertEqual(props("Consume")["BatchSize"], 1)
        self.assertEqual(props("Consume")["EventSourceArn"], build.attr("Jobs"))
        self.assertEqual(props("Consume")["FunctionName"], build.ref("Worker"))
        self.assertGreaterEqual(props("Jobs")["VisibilityTimeout"], 6 * props("Worker")["Timeout"])
        self.assertEqual(props("Jobs")["RedrivePolicy"],
                         dict(deadLetterTargetArn=build.attr("WorkerDLQ"), maxReceiveCount=4))
        self.assertGreater(props("WorkerDLQ")["MessageRetentionPeriod"],
                           props("Jobs")["MessageRetentionPeriod"])

    def test_monitoring(self):
        for name in resources("Lambda::Function"):
            self.assertEqual(props(name + "Alarm")["MetricName"], "Errors")
            self.assertEqual(props(name + "ThrottleAlarm")["MetricName"], "Throttles")
            self.assertEqual(props(name + "Logs")["RetentionInDays"], 14)
        for name in resources("CloudWatch::Alarm"):
            self.assertEqual(props(name)["AlarmActions"], [build.ref("Notifications")])
        self.assertEqual(props("RestAlarm")["MetricName"], "5XXError")
        self.assertEqual(len(json.loads(props("Dashboard")["DashboardBody"]["Fn::Sub"])["widgets"]), 5)

    def test_network_selection_and_dns_prerequisite(self):
        params = DOC["Parameters"]
        for name, kind in (("VpcId", "VPC"), ("PublicSubnetId", "Subnet")):
            self.assertEqual(params[name], {"Type": "AWS::EC2::" + kind + "::Id",
                                            "Description": params[name]["Description"]})
        rule = DOC["Rules"]["SubnetInVpc"]["Assertions"][0]["Assert"]
        self.assertEqual(rule, {"Fn::Equals": [{"Fn::ValueOf": ["PublicSubnetId", "VpcId"]},
                                              build.ref("VpcId")]})
        self.assertFalse(resources("EC2::VPC") | resources("EC2::Subnet") | resources("EC2::NatGateway"))
        self.assertEqual(props("DemoSecurityGroup")["VpcId"], build.ref("VpcId"))
        network = props("NodeLaunch")["LaunchTemplateData"]["NetworkInterfaces"]
        self.assertEqual(network, [{"DeviceIndex": 0, "AssociatePublicIpAddress": True,
                                   "DeleteOnTermination": True,
                                   "Groups": [build.ref("DemoSecurityGroup")],
                                   "SubnetId": build.ref("PublicSubnetId")}])

    def test_no_ingress_and_only_https_egress(self):
        self.assertEqual(resources("EC2::SecurityGroup"), {"DemoSecurityGroup"})
        self.assertFalse(resources("EC2::SecurityGroupIngress") | resources("EC2::SecurityGroupEgress"))
        group = props("DemoSecurityGroup")
        self.assertFalse(group.get("SecurityGroupIngress"))
        self.assertEqual(group["SecurityGroupEgress"], [
            {"IpProtocol": "tcp", "FromPort": 443, "ToPort": 443, "CidrIp": "0.0.0.0/0"}])

    def test_low_cost_regional_launch(self):
        ami = DOC["Parameters"]["LatestAL2023"]
        self.assertEqual(ami["Type"], "AWS::SSM::Parameter::Value<AWS::EC2::Image::Id>")
        self.assertEqual(ami["Default"],
                         "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64")
        self.assertEqual(ami["AllowedValues"], [ami["Default"]])
        self.assertEqual(resources("EC2::Instance"), {"DemoInstance"})
        self.assertEqual(props("DemoInstance")["LaunchTemplate"], {
            "LaunchTemplateId": build.ref("NodeLaunch"),
            "Version": build.attr("NodeLaunch", "LatestVersionNumber")})
        launch = props("NodeLaunch")["LaunchTemplateData"]
        self.assertEqual(launch["ImageId"], build.ref("LatestAL2023"))
        self.assertEqual(launch["InstanceType"], "t3.micro")
        self.assertEqual(launch["CreditSpecification"]["CpuCredits"], "standard")
        self.assertEqual(launch["MetadataOptions"], {
            "HttpTokens": "required", "HttpEndpoint": "enabled", "HttpPutResponseHopLimit": 1})
        self.assertEqual(launch["BlockDeviceMappings"], [{"DeviceName": "/dev/xvda", "Ebs": {
            "Encrypted": True, "VolumeType": "gp3", "VolumeSize": 8, "DeleteOnTermination": True}}])
        for entry in (launch, props("DemoInstance")):
            self.assertFalse({"KeyName", "UserData"} & set(entry))

    def test_ssm_profile_trust_and_dependencies(self):
        self.assertEqual(props("NodeLaunch")["LaunchTemplateData"]["IamInstanceProfile"],
                         {"Name": build.ref("NodeProfile")})
        self.assertEqual(props("NodeProfile")["Roles"], [build.ref("NodeRole")])
        self.assertEqual(props("NodeRole"), {
            "ManagedPolicyArns": [build.sub("arn:${AWS::Partition}:iam::aws:policy/AmazonSSMManagedInstanceCore")],
            "AssumeRolePolicyDocument": {"Version": "2012-10-17", "Statement": [
                {"Effect": "Allow", "Action": "sts:AssumeRole",
                 "Principal": {"Service": "ec2.amazonaws.com"}}]}})

    def test_unconditional_automation_and_outputs(self):
        self.assertFalse({"EnablePowerSchedules", "EnableMaintenance", "InstanceId"}
                         & set(DOC["Parameters"]))
        for name in ("ScheduleGroup", "StartSchedule", "StopSchedule", "StartRole", "StopRole",
                     "PatchScan", "DemoInstance", "NodeLaunch", "NodeRole", "NodeProfile",
                     "DemoSecurityGroup"):
            self.assertNotIn("Condition", RES[name])
        for key, name in (("DemoInstanceId", "DemoInstance"), ("PatchScanId", "PatchScan"),
                          ("StartScheduleName", "StartSchedule"), ("StopScheduleName", "StopSchedule"),
                          ("ScheduleGroupName", "ScheduleGroup"), ("DemoSecurityGroupId", "DemoSecurityGroup")):
            self.assertEqual(DOC["Outputs"][key]["Value"], build.ref(name))

    def test_scheduler_trust_and_instance_scope(self):
        self.assertIn({"Key": "Project", "Value": build.ref("ProjectName")}, props("DemoInstance")["Tags"])
        for verb in ("Start", "Stop"):
            trust = props(verb + "Role")["AssumeRolePolicyDocument"]["Statement"]
            self.assertEqual(trust, [{"Effect": "Allow", "Action": "sts:AssumeRole",
                                      "Principal": {"Service": "scheduler.amazonaws.com"},
                                      "Condition": {"StringEquals": {"aws:SourceAccount": build.ref("AWS::AccountId")},
                                                    "ArnEquals": {"aws:SourceArn": build.attr("ScheduleGroup")}}}])
            self.assertEqual(statements(verb), [{
                "Effect": "Allow", "Action": "ec2:" + verb + "Instances",
                "Resource": build.sub("arn:${AWS::Partition}:ec2:${AWS::Region}:${AWS::AccountId}:instance/${DemoInstance}"),
                "Condition": {"StringEquals": {"ec2:ResourceTag/Project": build.ref("ProjectName")}}}])

    def test_weekday_sdk_targets_and_times(self):
        self.assertEqual(resources("Scheduler::Schedule"), {"StartSchedule", "StopSchedule"})
        for verb, hour in (("Start", 8), ("Stop", 18)):
            plan = props(verb + "Schedule")
            self.assertEqual(plan["State"], "ENABLED")
            self.assertEqual(plan["GroupName"], build.ref("ScheduleGroup"))
            self.assertEqual(plan["FlexibleTimeWindow"]["Mode"], "OFF")
            self.assertEqual(plan["ScheduleExpressionTimezone"], "UTC")
            self.assertEqual(plan["ScheduleExpression"], f"cron(0 {hour} ? * MON-FRI *)")
            target = plan["Target"]
            self.assertEqual(target["RoleArn"], build.attr(verb + "Role"))
            self.assertEqual(target["Arn"], build.sub(
                "arn:${AWS::Partition}:scheduler:::aws-sdk:ec2:" + verb.lower() + "Instances"))
            self.assertEqual(json.loads(target["Input"]["Fn::Sub"]), {"InstanceIds": ["${DemoInstance}"]})

    def test_patch_scan_only_during_uptime(self):
        self.assertEqual(resources("SSM::Association"), {"PatchScan"})
        scan = props("PatchScan")
        self.assertEqual(scan["Name"], "AWS-RunPatchBaseline")
        self.assertEqual(scan["Parameters"], {"Operation": ["Scan"], "RebootOption": ["NoReboot"]})
        self.assertEqual(scan["Targets"], [{"Key": "InstanceIds", "Values": [build.ref("DemoInstance")]}])
        self.assertTrue(scan["ApplyOnlyAtCronInterval"])
        self.assertEqual(scan["ScheduleExpression"], "cron(0 14 ? * WED *)")
        hours = [int(props(k)["ScheduleExpression"].split()[1])
                 for k in ("StartSchedule", "PatchScan", "StopSchedule")]
        self.assertLess(hours[0], hours[1])
        self.assertLess(hours[1], hours[2])
