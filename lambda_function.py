"""
EMR Managed Scaling ROI Calculator - AWS Lambda Version

Deploy as a Lambda function to easily run in any AWS account.
Requires IAM role with CloudWatch, EMR, and Cost Explorer read permissions.

Event payload examples:

1. Two-cluster comparison:
{
    "mode": "two_cluster",
    "fixed_cluster": "j-XXXXXXXXXXXXX",
    "managed_cluster": "j-YYYYYYYYYYYYY",
    "days": 7,
    "instance_type": "r6g.8xlarge",
    "region": "us-east-1"
}

2. Single-cluster before/after:
{
    "mode": "before_after",
    "cluster": "j-XXXXXXXXXXXXX",
    "before_start": "2026-05-01",
    "before_end": "2026-05-07",
    "after_start": "2026-05-08",
    "after_end": "2026-05-14",
    "instance_type": "r6g.8xlarge",
    "region": "us-east-1"
}

3. Demo mode (no real clusters needed):
{
    "mode": "demo",
    "days": 7,
    "instance_type": "r6g.8xlarge"
}
"""

import json
from datetime import datetime, timedelta, timezone

import boto3


# Embedded configuration (no filesystem dependency)
CONFIG = {
    "region": "us-east-1",
    "instance_pricing": {
        "r6g.xlarge": 0.2688,
        "r6g.2xlarge": 0.5376,
        "r6g.4xlarge": 1.0752,
        "r6g.8xlarge": 2.1504,
        "r6g.12xlarge": 3.2256,
        "r6g.16xlarge": 4.3008,
        "r5.xlarge": 0.252,
        "r5.2xlarge": 0.504,
        "r5.4xlarge": 1.008,
        "r5.8xlarge": 2.016,
        "r5.12xlarge": 3.024,
        "r5.16xlarge": 4.032,
        "m5.xlarge": 0.192,
        "m5.2xlarge": 0.384,
        "m5.4xlarge": 0.768,
        "m5.8xlarge": 1.536,
        "m6g.xlarge": 0.154,
        "m6g.2xlarge": 0.308,
        "m6g.4xlarge": 0.616,
        "m6g.8xlarge": 1.232,
    },
    "emr_surcharge": {
        "xlarge": 0.048,
        "2xlarge": 0.096,
        "4xlarge": 0.192,
        "8xlarge": 0.27,
        "12xlarge": 0.27,
        "16xlarge": 0.27,
    },
}

METRIC_NAMES = [
    "TotalNodesRunning",
    "TotalNodesRequested",
    "CoreNodesRunning",
    "TaskNodesRunning",
    "YARNMemoryAvailablePercentage",
    "ContainerPendingRatio",
    "AppsRunning",
    "AppsPending",
    "IsIdle",
]


def get_cluster_info(emr_client, cluster_id: str) -> dict:
    """Get cluster metadata."""
    try:
        resp = emr_client.describe_cluster(ClusterId=cluster_id)
        cluster = resp["Cluster"]
        instance_groups = emr_client.list_instance_groups(ClusterId=cluster_id)
        return {
            "id": cluster_id,
            "name": cluster.get("Name", "Unknown"),
            "state": cluster["Status"]["State"],
            "release": cluster.get("ReleaseLabel", "Unknown"),
            "managed_scaling": cluster.get("ManagedScalingPolicy") is not None,
            "instance_groups": [
                {
                    "name": ig.get("Name"),
                    "instance_type": ig.get("InstanceType"),
                    "requested_count": ig.get("RequestedInstanceCount"),
                    "running_count": ig.get("RunningInstanceCount"),
                    "market": ig.get("Market"),
                }
                for ig in instance_groups.get("InstanceGroups", [])
            ],
        }
    except Exception as e:
        return {"error": str(e), "id": cluster_id}


def calculate_period(start_time: datetime, end_time: datetime) -> int:
    """Calculate appropriate CloudWatch period to stay under 1440 datapoint limit."""
    total_seconds = (end_time - start_time).total_seconds()
    # CloudWatch allows max 1440 datapoints per request
    min_period = int(total_seconds / 1440) + 1
    # Round up to nearest 60s (CloudWatch requires period in multiples of 60)
    min_period = ((min_period + 59) // 60) * 60
    # Minimum 300s (5 min) for reasonable granularity
    return max(300, min_period)


def get_metric_average(cw_client, cluster_id: str, metric_name: str,
                       start_time: datetime, end_time: datetime, period: int = None) -> dict:
    """Get average value of a CloudWatch metric over a time range."""
    if period is None:
        period = calculate_period(start_time, end_time)
    try:
        resp = cw_client.get_metric_statistics(
            Namespace="AWS/ElasticMapReduce",
            MetricName=metric_name,
            Dimensions=[{"Name": "JobFlowId", "Value": cluster_id}],
            StartTime=start_time,
            EndTime=end_time,
            Period=period,
            Statistics=["Average", "Maximum", "Minimum"],
        )
        datapoints = resp.get("Datapoints", [])
        if not datapoints:
            return {"average": None, "max": None, "min": None, "datapoints": 0}

        avg = sum(d["Average"] for d in datapoints) / len(datapoints)
        max_val = max(d["Maximum"] for d in datapoints)
        min_val = min(d["Minimum"] for d in datapoints)

        return {
            "average": round(avg, 2),
            "max": round(max_val, 2),
            "min": round(min_val, 2),
            "datapoints": len(datapoints),
        }
    except Exception as e:
        return {"average": None, "max": None, "min": None, "datapoints": 0, "error": str(e)}


def collect_all_metrics(cw_client, cluster_id: str, start_time: datetime,
                        end_time: datetime, period: int = None) -> dict:
    """Collect all relevant metrics for a cluster."""
    metrics = {}
    for metric_name in METRIC_NAMES:
        metrics[metric_name] = get_metric_average(
            cw_client, cluster_id, metric_name, start_time, end_time, period
        )
    return metrics


def calculate_roi(fixed_metrics: dict, managed_metrics: dict, hours: float,
                  instance_type: str = "r6g.8xlarge") -> dict:
    """Calculate ROI comparing fixed vs managed scaling."""
    fixed_nodes_avg = fixed_metrics.get("TotalNodesRunning", {}).get("average")
    managed_nodes_avg = managed_metrics.get("TotalNodesRunning", {}).get("average")

    if fixed_nodes_avg is None or managed_nodes_avg is None:
        return {"error": "Insufficient data to calculate ROI - no TotalNodesRunning metrics found"}

    # Utilization
    fixed_yarn_avail = fixed_metrics.get("YARNMemoryAvailablePercentage", {}).get("average")
    managed_yarn_avail = managed_metrics.get("YARNMemoryAvailablePercentage", {}).get("average")

    fixed_utilization = (100 - fixed_yarn_avail) if fixed_yarn_avail is not None else None
    managed_utilization = (100 - managed_yarn_avail) if managed_yarn_avail is not None else None

    # Cost calculation
    instance_price = CONFIG["instance_pricing"].get(instance_type, 0.50)
    size = instance_type.split(".")[-1] if "." in instance_type else "xlarge"
    emr_surcharge = CONFIG["emr_surcharge"].get(size, 0.048)
    total_hourly_rate = instance_price + emr_surcharge

    fixed_cost = fixed_nodes_avg * total_hourly_rate * hours
    managed_cost = managed_nodes_avg * total_hourly_rate * hours
    savings = fixed_cost - managed_cost
    savings_pct = (savings / fixed_cost * 100) if fixed_cost > 0 else 0

    node_reduction_pct = (
        (fixed_nodes_avg - managed_nodes_avg) / fixed_nodes_avg * 100
        if fixed_nodes_avg > 0
        else 0
    )

    return {
        "resource_utilization": {
            "fixed_yarn_utilization_pct": round(fixed_utilization, 1) if fixed_utilization else None,
            "managed_yarn_utilization_pct": round(managed_utilization, 1) if managed_utilization else None,
            "utilization_improvement_pp": (
                round(managed_utilization - fixed_utilization, 1)
                if fixed_utilization and managed_utilization
                else None
            ),
        },
        "capacity": {
            "fixed_avg_nodes": round(fixed_nodes_avg, 1),
            "managed_avg_nodes": round(managed_nodes_avg, 1),
            "node_reduction_pct": round(node_reduction_pct, 1),
            "fixed_max_nodes": fixed_metrics.get("TotalNodesRunning", {}).get("max"),
            "managed_max_nodes": managed_metrics.get("TotalNodesRunning", {}).get("max"),
        },
        "cost_savings": {
            "instance_type": instance_type,
            "hourly_rate_per_node": round(total_hourly_rate, 4),
            "analysis_hours": round(hours, 1),
            "fixed_cost_usd": round(fixed_cost, 2),
            "managed_cost_usd": round(managed_cost, 2),
            "savings_usd": round(savings, 2),
            "savings_pct": round(savings_pct, 1),
            "projected_monthly_savings_usd": round(savings * (720 / hours), 2) if hours > 0 else 0,
            "projected_annual_savings_usd": round(savings * (8760 / hours), 2) if hours > 0 else 0,
        },
        "workload": {
            "fixed_avg_apps_running": fixed_metrics.get("AppsRunning", {}).get("average"),
            "managed_avg_apps_running": managed_metrics.get("AppsRunning", {}).get("average"),
            "fixed_container_pending_ratio": fixed_metrics.get("ContainerPendingRatio", {}).get("average"),
            "managed_container_pending_ratio": managed_metrics.get("ContainerPendingRatio", {}).get("average"),
        },
    }


def generate_demo_data() -> tuple:
    """Generate mock data for demo/testing."""
    fixed_metrics = {
        "TotalNodesRunning": {"average": 12.0, "max": 12.0, "min": 12.0, "datapoints": 2016},
        "TotalNodesRequested": {"average": 12.0, "max": 12.0, "min": 12.0, "datapoints": 2016},
        "CoreNodesRunning": {"average": 8.0, "max": 8.0, "min": 8.0, "datapoints": 2016},
        "TaskNodesRunning": {"average": 4.0, "max": 4.0, "min": 4.0, "datapoints": 2016},
        "YARNMemoryAvailablePercentage": {"average": 47.7, "max": 82.0, "min": 12.0, "datapoints": 2016},
        "ContainerPendingRatio": {"average": 0.02, "max": 0.15, "min": 0.0, "datapoints": 2016},
        "AppsRunning": {"average": 3.2, "max": 8.0, "min": 0.0, "datapoints": 2016},
        "AppsPending": {"average": 0.4, "max": 3.0, "min": 0.0, "datapoints": 2016},
        "IsIdle": {"average": 0.18, "max": 1.0, "min": 0.0, "datapoints": 2016},
    }

    managed_metrics = {
        "TotalNodesRunning": {"average": 7.2, "max": 15.0, "min": 2.0, "datapoints": 2016},
        "TotalNodesRequested": {"average": 7.0, "max": 15.0, "min": 2.0, "datapoints": 2016},
        "CoreNodesRunning": {"average": 4.8, "max": 10.0, "min": 2.0, "datapoints": 2016},
        "TaskNodesRunning": {"average": 2.4, "max": 5.0, "min": 0.0, "datapoints": 2016},
        "YARNMemoryAvailablePercentage": {"average": 21.4, "max": 65.0, "min": 5.0, "datapoints": 2016},
        "ContainerPendingRatio": {"average": 0.05, "max": 0.22, "min": 0.0, "datapoints": 2016},
        "AppsRunning": {"average": 3.1, "max": 8.0, "min": 0.0, "datapoints": 2016},
        "AppsPending": {"average": 0.6, "max": 4.0, "min": 0.0, "datapoints": 2016},
        "IsIdle": {"average": 0.05, "max": 1.0, "min": 0.0, "datapoints": 2016},
    }

    return fixed_metrics, managed_metrics


def lambda_handler(event, context):
    """
    AWS Lambda entry point.

    Returns JSON with ROI analysis results.
    """
    mode = event.get("mode", "demo")
    region = event.get("region", CONFIG["region"])
    instance_type = event.get("instance_type", "r6g.8xlarge")
    days = event.get("days", 7)

    try:
        # --- Demo mode ---
        if mode == "demo":
            fixed_metrics, managed_metrics = generate_demo_data()
            hours = days * 24
            roi_results = calculate_roi(fixed_metrics, managed_metrics, hours, instance_type)
            return {
                "statusCode": 200,
                "body": {
                    "mode": "demo",
                    "analysis_period_days": days,
                    "roi": roi_results,
                },
            }

        # --- Two-cluster comparison ---
        elif mode == "two_cluster":
            fixed_cluster = event.get("fixed_cluster")
            managed_cluster = event.get("managed_cluster")

            if not fixed_cluster or not managed_cluster:
                return {
                    "statusCode": 400,
                    "body": {"error": "two_cluster mode requires 'fixed_cluster' and 'managed_cluster'"},
                }

            # Time range
            if event.get("start_date") and event.get("end_date"):
                start_time = datetime.strptime(event["start_date"], "%Y-%m-%d").replace(tzinfo=timezone.utc)
                end_time = datetime.strptime(event["end_date"], "%Y-%m-%d").replace(tzinfo=timezone.utc)
            else:
                end_time = datetime.now(timezone.utc)
                start_time = end_time - timedelta(days=days)

            hours = (end_time - start_time).total_seconds() / 3600

            # Collect metrics
            cw_client = boto3.client("cloudwatch", region_name=region)
            emr_client = boto3.client("emr", region_name=region)

            fixed_info = get_cluster_info(emr_client, fixed_cluster)
            managed_info = get_cluster_info(emr_client, managed_cluster)

            fixed_metrics = collect_all_metrics(cw_client, fixed_cluster, start_time, end_time)
            managed_metrics = collect_all_metrics(cw_client, managed_cluster, start_time, end_time)

            roi_results = calculate_roi(fixed_metrics, managed_metrics, hours, instance_type)

            return {
                "statusCode": 200,
                "body": {
                    "mode": "two_cluster",
                    "analysis_period": {
                        "start": start_time.isoformat(),
                        "end": end_time.isoformat(),
                        "hours": round(hours, 1),
                    },
                    "clusters": {
                        "fixed": fixed_info,
                        "managed": managed_info,
                    },
                    "metrics": {
                        "fixed": fixed_metrics,
                        "managed": managed_metrics,
                    },
                    "roi": roi_results,
                },
            }

        # --- Before/after mode ---
        elif mode == "before_after":
            cluster_id = event.get("cluster")
            before_start = event.get("before_start")
            before_end = event.get("before_end")
            after_start = event.get("after_start")
            after_end = event.get("after_end")

            if not all([cluster_id, before_start, before_end, after_start, after_end]):
                return {
                    "statusCode": 400,
                    "body": {
                        "error": "before_after mode requires 'cluster', 'before_start', 'before_end', 'after_start', 'after_end'"
                    },
                }

            before_start_dt = datetime.strptime(before_start, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            before_end_dt = datetime.strptime(before_end, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            after_start_dt = datetime.strptime(after_start, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            after_end_dt = datetime.strptime(after_end, "%Y-%m-%d").replace(tzinfo=timezone.utc)

            hours = (after_end_dt - after_start_dt).total_seconds() / 3600

            cw_client = boto3.client("cloudwatch", region_name=region)
            emr_client = boto3.client("emr", region_name=region)

            cluster_info = get_cluster_info(emr_client, cluster_id)

            fixed_metrics = collect_all_metrics(cw_client, cluster_id, before_start_dt, before_end_dt)
            managed_metrics = collect_all_metrics(cw_client, cluster_id, after_start_dt, after_end_dt)

            roi_results = calculate_roi(fixed_metrics, managed_metrics, hours, instance_type)

            return {
                "statusCode": 200,
                "body": {
                    "mode": "before_after",
                    "cluster": cluster_info,
                    "analysis_period": {
                        "before": {"start": before_start, "end": before_end},
                        "after": {"start": after_start, "end": after_end},
                        "hours": round(hours, 1),
                    },
                    "metrics": {
                        "before": fixed_metrics,
                        "after": managed_metrics,
                    },
                    "roi": roi_results,
                },
            }

        else:
            return {
                "statusCode": 400,
                "body": {"error": f"Unknown mode: '{mode}'. Use 'demo', 'two_cluster', or 'before_after'"},
            }

    except Exception as e:
        return {
            "statusCode": 500,
            "body": {"error": str(e), "error_type": type(e).__name__},
        }
