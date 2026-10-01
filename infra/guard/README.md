# Pinned AWS Guard rules

Vendored from aws-cloudformation/aws-guard-rules-registry revision
`7f7340c26ae5d5e8874651dbffeb12e0e9f505b6`, paths `rules/aws/amazon_s3/`
and `rules/aws/amazon_ec2/`. Preserve each file's upstream license header.
Guard 3.2.1 checks public S3 access, encryption, versioning and encrypted volumes.
These checks do not validate all runtime permissions or deployment behavior.

Run `cfn-guard validate --rules infra/guard --data infra/shadow.json --output-format json`.
