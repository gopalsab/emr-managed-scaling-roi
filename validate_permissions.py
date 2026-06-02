#!/usr/bin/env python3
"""
Validate IAM permissions required for the EMR Scaling ROI Calculator.

Run this before using the main script to ensure you have proper access.
"""

import sys

import boto3
from botocore.exceptions import ClientError, NoCredentialsError


def check_permission(client, operation, kwargs, description):
    """Test a single API call and report success/failure."""
    try:
        getattr(client, operation)(**kwargs)
        print(f"  ✅ {description}")
        return True
    except ClientError as e:
        code = e.response["Error"]["Code"]
        if code in ("AccessDenied", "AccessDeniedException", "UnauthorizedOperation"):
            print(f"  ❌ {description} - ACCESS DENIED")
            return False
        elif code in ("InvalidParameterValue", "ValidationException", "ResourceNotFoundException"):
            # Permission exists, just invalid params (that's fine for validation)
            print(f"  ✅ {description} (permission OK, test params invalid)")
            return True
        else:
            print(f"  ⚠️  {description} - Error: {code}: {e.response['Error']['Message']}")
            return True  # Not a permission issue
    except NoCredentialsError:
        print(f"  ❌ {description} - NO CREDENTIALS CONFIGURED")
        return False
    except Exception as e:
        print(f"  ⚠️  {description} - Unexpected: {e}")
        return True


def main():
    region = "us-east-1"
    if len(sys.argv) > 1:
        region = sys.argv[1]

    print(f"Validating IAM permissions for EMR Scaling ROI Calculator")
    print(f"Region: {region}")
    print("=" * 60)

    all_passed = True

    # Check identity
    print("\n📋 Current Identity:")
    try:
        sts = boto3.client("sts", region_name=region)
        identity = sts.get_caller_identity()
        print(f"  Account: {identity['Account']}")
        print(f"  ARN: {identity['Arn']}")
        print(f"  User/Role: {identity['Arn'].split('/')[-1]}")
    except Exception as e:
        print(f"  ❌ Cannot determine identity: {e}")
        print("\n  Please configure AWS credentials (aws configure or environment variables)")
        sys.exit(1)

    # CloudWatch permissions
    print("\n☁️  CloudWatch Permissions:")
    cw = boto3.client("cloudwatch", region_name=region)

    checks = [
        (cw, "list_metrics", {"Namespace": "AWS/ElasticMapReduce"}, "cloudwatch:ListMetrics"),
        (
            cw,
            "get_metric_statistics",
            {
                "Namespace": "AWS/ElasticMapReduce",
                "MetricName": "TotalNodesRunning",
                "Dimensions": [{"Name": "JobFlowId", "Value": "j-TESTVALIDATION"}],
                "StartTime": "2026-01-01T00:00:00Z",
                "EndTime": "2026-01-02T00:00:00Z",
                "Period": 300,
                "Statistics": ["Average"],
            },
            "cloudwatch:GetMetricStatistics",
        ),
    ]

    for client, op, kwargs, desc in checks:
        if not check_permission(client, op, kwargs, desc):
            all_passed = False

    # EMR permissions
    print("\n🖥️  EMR Permissions:")
    emr = boto3.client("emr", region_name=region)

    emr_checks = [
        (emr, "list_clusters", {"ClusterStates": ["WAITING"]}, "elasticmapreduce:ListClusters"),
        (
            emr,
            "describe_cluster",
            {"ClusterId": "j-TESTVALIDATION"},
            "elasticmapreduce:DescribeCluster",
        ),
        (
            emr,
            "list_instance_groups",
            {"ClusterId": "j-TESTVALIDATION"},
            "elasticmapreduce:ListInstanceGroups",
        ),
    ]

    for client, op, kwargs, desc in emr_checks:
        if not check_permission(client, op, kwargs, desc):
            all_passed = False

    # Cost Explorer permissions (optional but recommended)
    print("\n💰 Cost Explorer Permissions (optional):")
    ce = boto3.client("ce", region_name=region)

    ce_checks = [
        (
            ce,
            "get_cost_and_usage",
            {
                "TimePeriod": {"Start": "2026-05-01", "End": "2026-05-02"},
                "Granularity": "DAILY",
                "Metrics": ["UnblendedCost"],
            },
            "ce:GetCostAndUsage",
        ),
    ]

    for client, op, kwargs, desc in ce_checks:
        if not check_permission(client, op, kwargs, desc):
            print(f"    → This is optional. Cost Explorer enhances the report but isn't required.")

    # Summary
    print("\n" + "=" * 60)
    if all_passed:
        print("✅ All required permissions validated successfully!")
        print("\nYou can now run:")
        print("  python emr_scaling_roi.py --demo  (test with mock data)")
        print("  python emr_scaling_roi.py --fixed-cluster j-XXX --managed-cluster j-YYY --days 7")
    else:
        print("❌ Some permissions are missing. Please update your IAM policy.")
        print("\nRequired IAM policy is documented in README.md")

    return 0 if all_passed else 1


if __name__ == "__main__":
    sys.exit(main())
