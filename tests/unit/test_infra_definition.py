import json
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
