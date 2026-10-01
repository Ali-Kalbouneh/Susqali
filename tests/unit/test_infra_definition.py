import json
from configparser import ConfigParser
from pathlib import Path


def test_review_template_keeps_region_network_secret_and_data_boundaries(repo_root: Path) -> None:
    template = json.loads((repo_root / "infra/shadow.json").read_bytes())
    resources = template["Resources"]
    assert template["Conditions"]["SelectedRegion"]["Fn::Equals"][1] == "us-east-2"
    assert all(resource["Condition"] == "SelectedRegion" for resource in resources.values())
    group = resources["Network"]["Properties"]
    assert not group.get("SecurityGroupIngress")
    worker = resources["Worker"]["Properties"]
    assert worker["MetadataOptions"]["HttpTokens"] == "required"
    assert "KeyName" not in worker and "UserData" not in worker
    for name in ("Archive", "Data", "Logs", "AlertKey"):
        assert resources[name]["DeletionPolicy"] == "Retain"
        assert resources[name]["UpdateReplacePolicy"] == "Retain"
    assert resources["Data"]["Properties"]["Encrypted"] is True
    bucket = resources["Archive"]["Properties"]
    assert all(bucket["PublicAccessBlockConfiguration"].values())
    assert bucket["VersioningConfiguration"]["Status"] == "Enabled"
    assert resources["Alerts"]["Properties"]["KmsMasterKeyId"] == {
        "Fn::GetAtt": ["AlertKey", "Arn"]
    }
    statements = resources["WorkerRole"]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
    secret = next(s for s in statements if "secretsmanager:GetSecretValue" in s["Action"])
    assert secret["Resource"] == {"Ref": "ExistingSecretArn"}
    actions = {action for s in statements for action in s["Action"]}
    assert not {"secretsmanager:PutSecretValue", "s3:DeleteObject", "iam:PassRole"} & actions


def test_internal_alert_delivery_and_audit_are_scoped(repo_root: Path) -> None:
    resources = json.loads((repo_root / "infra/shadow.json").read_bytes())["Resources"]
    queue = resources["AlertInbox"]["Properties"]
    assert queue["SqsManagedSseEnabled"] is True
    subscription = resources["AlertInboxSubscription"]["Properties"]
    assert subscription["Protocol"] == "sqs"
    policy = resources["AlertInboxPolicy"]["Properties"]["PolicyDocument"]["Statement"][0]
    assert policy["Condition"]["ArnEquals"]["aws:SourceArn"] == {"Ref": "Alerts"}
    assert policy["Condition"]["StringEquals"]["aws:SourceAccount"] == {"Ref": "AWS::AccountId"}
    trail = resources["AuditTrail"]["Properties"]
    assert trail["IsLogging"] is True and trail["IsMultiRegionTrail"] is False
    assert trail["EnableLogFileValidation"] is True
    statements = resources["AuditPolicy"]["Properties"]["PolicyDocument"]["Statement"]
    for statement in statements[1:]:
        assert "aws:SourceArn" in statement["Condition"]["StringEquals"]
    assert resources["AuditBucket"]["DeletionPolicy"] == "Retain"


def test_supervisor_is_unprivileged_shadow_without_human_credentials(repo_root: Path) -> None:
    unit = (repo_root / "infra/susqali-capture.service").read_text()
    for directive in (
        "User=susqali",
        "Environment=BOT_MODE=shadow",
        "Restart=always",
        "--instance-role",
        "ProtectSystem=strict",
        "NoNewPrivileges=true",
        "AWS_SHARED_CREDENTIALS_FILE=/dev/null",
        "UnsetEnvironment=AWS_PROFILE",
    ):
        assert directive in unit
    assert "--region us-east-2" in unit and "ReadWritePaths=/var/lib/susqali" in unit


def test_shadow_health_alerts_fail_closed_and_publishing_is_scoped(repo_root: Path) -> None:
    resources = json.loads((repo_root / "infra/shadow.json").read_bytes())["Resources"]
    alarm_names = []
    for name in ("Instance", "Heartbeat", "Archive", "Feeds", "Disk"):
        alarm = resources[name + "Alarm"]["Properties"]
        assert alarm["TreatMissingData"] == "breaching"
        assert alarm["AlarmActions"] == [{"Ref": "Alerts"}]
        alarm_names.append(alarm["AlarmName"]["Fn::Sub"])
    topic = resources["AlertTopicPolicy"]["Properties"]["PolicyDocument"]["Statement"][0]
    allowed = topic["Condition"]["ArnEquals"]["aws:SourceArn"]
    assert len(allowed) == len(alarm_names)
    assert all(any(a["Fn::Sub"].endswith(name) for a in allowed) for name in alarm_names)
    assert resources["DiskAlarm"]["Properties"]["Threshold"] == 1_000_000_000
    for name in ("Heartbeat", "Archive", "Feeds"):
        assert resources[name + "Alarm"]["Properties"]["Threshold"] == 1


def test_maintenance_start_limit_allows_every_scheduled_healthy_run(repo_root: Path) -> None:
    service, timer = (
        ConfigParser(interpolation=None, strict=False),
        ConfigParser(interpolation=None, strict=False),
    )
    service.read(repo_root / "infra/susqali-maintenance.service")
    timer.read(repo_root / "infra/susqali-maintenance.timer")
    interval = service.getint("Unit", "StartLimitIntervalSec")
    burst = service.getint("Unit", "StartLimitBurst")
    period = int(timer.get("Timer", "OnUnitInactiveSec"))
    assert interval > 0 and period > 0 and burst > 0
    # systemd counts successful timer-triggered starts as well as failures.
    # Allow the nominal schedule throughout a complete rate-limit window.
    assert interval // period + 1 <= burst
    assert service.get("Service", "Type") == "oneshot"
    assert not service.has_option("Service", "Restart")
