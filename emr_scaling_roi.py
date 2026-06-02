#!/usr/bin/env python3
"""
EMR Managed Scaling ROI Calculator

Compares resource utilization and cost between:
- Fixed-capacity EMR cluster (no managed scaling)
- EMR cluster with Managed Scaling enabled

Supports:
1. Two-cluster comparison (A/B test)
2. Single-cluster before/after comparison (time-based)
3. Demo mode with mock data (for testing without AWS access)
"""

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from typing import Optional

import boto3
import yaml
from tabulate import tabulate


def load_config(config_path: str = "config.yaml") -> dict:
    """Load configuration from YAML file."""
    try:
        with open(config_path, "r") as f:
            return yaml.safe_load(f)
    except FileNotFoundError:
        print(f"Warning: {config_path} not found, using defaults")
        return {"region": "us-east-1", "defaults": {"period_days": 7, "metric_period_seconds": 300}}


class EMRMetricsCollector:
    """Collect CloudWatch metrics for EMR clusters."""

    def __init__(self, region: str = "us-east-1"):
        self.cw_client = boto3.client("cloudwatch", region_name=region)
        self.emr_client = boto3.client("emr", region_name=region)
        self.region = region

    def get_cluster_info(self, cluster_id: str) -> dict:
        """Get cluster metadata including instance types."""
        try:
            resp = self.emr_client.describe_cluster(ClusterId=cluster_id)
            cluster = resp["Cluster"]

            instance_groups = self.emr_client.list_instance_groups(ClusterId=cluster_id)

            return {
                "id": cluster_id,
                "name": cluster.get("Name", "Unknown"),
                "state": cluster["Status"]["State"],
                "release": cluster.get("ReleaseLabel", "Unknown"),
                "managed_scaling": cluster.get("ManagedScalingPolicy") is not None,
                "instance_groups": instance_groups.get("InstanceGroups", []),
                "normalized_instance_hours": cluster.get("NormalizedInstanceHours", 0),
            }
        except Exception as e:
            print(f"Error getting cluster info for {cluster_id}: {e}")
            return None

    def get_metric_average(
        self,
        cluster_id: str,
        metric_name: str,
        start_time: datetime,
        end_time: datetime,
        period: int = 300,
    ) -> dict:
        """Get average value of a CloudWatch metric over a time range."""
        try:
            resp = self.cw_client.get_metric_statistics(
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
            print(f"  Warning: Could not get {metric_name} for {cluster_id}: {e}")
            return {"average": None, "max": None, "min": None, "datapoints": 0}

    def collect_all_metrics(
        self, cluster_id: str, start_time: datetime, end_time: datetime, period: int = 300
    ) -> dict:
        """Collect all relevant metrics for a cluster."""
        metrics = {}

        metric_names = [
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

        print(f"  Collecting metrics for cluster {cluster_id}...")
        for metric_name in metric_names:
            metrics[metric_name] = self.get_metric_average(
                cluster_id, metric_name, start_time, end_time, period
            )
            if metrics[metric_name]["average"] is not None:
                print(f"    {metric_name}: avg={metrics[metric_name]['average']}")

        return metrics


class ROICalculator:
    """Calculate ROI from managed scaling metrics."""

    def __init__(self, config: dict):
        self.config = config
        self.instance_pricing = config.get("instance_pricing", {})
        self.emr_surcharge = config.get("emr_surcharge", {})

    def get_instance_price(self, instance_type: str) -> float:
        """Get hourly price for an instance type."""
        price = self.instance_pricing.get(instance_type)
        if price:
            return price
        # Default fallback
        print(f"  Warning: No price found for {instance_type}, using $0.50/hr estimate")
        return 0.50

    def get_emr_surcharge(self, instance_type: str) -> float:
        """Get EMR surcharge for instance size."""
        size = instance_type.split(".")[-1] if "." in instance_type else "xlarge"
        return self.emr_surcharge.get(size, 0.048)

    def calculate_roi(
        self,
        fixed_metrics: dict,
        managed_metrics: dict,
        hours: float,
        instance_type: str = "r6g.8xlarge",
    ) -> dict:
        """Calculate ROI comparing fixed vs managed scaling."""
        fixed_nodes_avg = fixed_metrics.get("TotalNodesRunning", {}).get("average")
        managed_nodes_avg = managed_metrics.get("TotalNodesRunning", {}).get("average")

        if fixed_nodes_avg is None or managed_nodes_avg is None:
            return {"error": "Insufficient data to calculate ROI"}

        # Utilization
        fixed_yarn_avail = fixed_metrics.get("YARNMemoryAvailablePercentage", {}).get("average")
        managed_yarn_avail = managed_metrics.get("YARNMemoryAvailablePercentage", {}).get("average")

        fixed_utilization = (100 - fixed_yarn_avail) if fixed_yarn_avail is not None else None
        managed_utilization = (100 - managed_yarn_avail) if managed_yarn_avail is not None else None

        # Cost calculation
        instance_price = self.get_instance_price(instance_type)
        emr_surcharge = self.get_emr_surcharge(instance_type)
        total_hourly_rate = instance_price + emr_surcharge

        fixed_cost = fixed_nodes_avg * total_hourly_rate * hours
        managed_cost = managed_nodes_avg * total_hourly_rate * hours
        savings = fixed_cost - managed_cost
        savings_pct = (savings / fixed_cost * 100) if fixed_cost > 0 else 0

        # Node reduction
        node_reduction_pct = (
            (fixed_nodes_avg - managed_nodes_avg) / fixed_nodes_avg * 100
            if fixed_nodes_avg > 0
            else 0
        )

        return {
            "resource_utilization": {
                "fixed_yarn_utilization_pct": round(fixed_utilization, 1) if fixed_utilization else "N/A",
                "managed_yarn_utilization_pct": round(managed_utilization, 1) if managed_utilization else "N/A",
                "utilization_improvement_pp": (
                    round(managed_utilization - fixed_utilization, 1)
                    if fixed_utilization and managed_utilization
                    else "N/A"
                ),
            },
            "capacity": {
                "fixed_avg_nodes": round(fixed_nodes_avg, 1),
                "managed_avg_nodes": round(managed_nodes_avg, 1),
                "node_reduction_pct": round(node_reduction_pct, 1),
                "fixed_max_nodes": fixed_metrics.get("TotalNodesRunning", {}).get("max", "N/A"),
                "managed_max_nodes": managed_metrics.get("TotalNodesRunning", {}).get("max", "N/A"),
            },
            "cost_savings": {
                "instance_type": instance_type,
                "hourly_rate_per_node": round(total_hourly_rate, 4),
                "analysis_hours": round(hours, 1),
                "fixed_cost": round(fixed_cost, 2),
                "managed_cost": round(managed_cost, 2),
                "savings": round(savings, 2),
                "savings_pct": round(savings_pct, 1),
                "projected_monthly_savings": round(savings * (720 / hours), 2) if hours > 0 else 0,
                "projected_annual_savings": round(savings * (8760 / hours), 2) if hours > 0 else 0,
            },
            "workload": {
                "fixed_avg_apps_running": fixed_metrics.get("AppsRunning", {}).get("average", "N/A"),
                "managed_avg_apps_running": managed_metrics.get("AppsRunning", {}).get("average", "N/A"),
                "fixed_container_pending_ratio": fixed_metrics.get("ContainerPendingRatio", {}).get("average", "N/A"),
                "managed_container_pending_ratio": managed_metrics.get("ContainerPendingRatio", {}).get("average", "N/A"),
            },
        }


def generate_demo_data() -> tuple:
    """Generate mock data for demo/testing without AWS access."""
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


def print_report(roi_results: dict, analysis_period: str):
    """Print formatted ROI report to console."""
    ru = roi_results["resource_utilization"]
    cap = roi_results["capacity"]
    cost = roi_results["cost_savings"]
    wl = roi_results["workload"]

    print("\n")
    print("╔══════════════════════════════════════════════════════════════════╗")
    print("║           EMR Managed Scaling ROI Report                        ║")
    print("╠══════════════════════════════════════════════════════════════════╣")
    print(f"║ Analysis Period: {analysis_period:<47}║")
    print(f"║ Instance Type: {cost['instance_type']:<49}║")
    print(f"║ Rate: ${cost['hourly_rate_per_node']}/hr per node (incl. EMR surcharge)      ║")
    print("╠══════════════════════════════════════════════════════════════════╣")
    print("║ RESOURCE UTILIZATION                                            ║")
    print(f"║   Fixed Cluster YARN Utilization:     {str(ru['fixed_yarn_utilization_pct'])+'%':<25}║")
    print(f"║   Managed Scaling YARN Utilization:   {str(ru['managed_yarn_utilization_pct'])+'%':<25}║")
    print(f"║   Utilization Improvement:            +{str(ru['utilization_improvement_pp'])} pp{' ':<20}║")
    print("╠══════════════════════════════════════════════════════════════════╣")
    print("║ CAPACITY                                                        ║")
    print(f"║   Fixed Cluster Avg Nodes:            {str(cap['fixed_avg_nodes']):<25}║")
    print(f"║   Managed Scaling Avg Nodes:          {str(cap['managed_avg_nodes']):<25}║")
    print(f"║   Peak Nodes (Fixed):                 {str(cap['fixed_max_nodes']):<25}║")
    print(f"║   Peak Nodes (Managed):               {str(cap['managed_max_nodes']):<25}║")
    print(f"║   Node Reduction:                     {str(cap['node_reduction_pct'])+'%':<25}║")
    print("╠══════════════════════════════════════════════════════════════════╣")
    print("║ COST SAVINGS                                                    ║")
    print(f"║   Fixed Cluster Cost:                 ${cost['fixed_cost']:>12,.2f}{' ':<11}║")
    print(f"║   Managed Scaling Cost:               ${cost['managed_cost']:>12,.2f}{' ':<11}║")
    print(f"║   Savings:                            ${cost['savings']:>12,.2f} ({cost['savings_pct']}%){' ':<4}║")
    print(f"║   Projected Monthly Savings:          ${cost['projected_monthly_savings']:>12,.2f}{' ':<11}║")
    print(f"║   Projected Annual Savings:           ${cost['projected_annual_savings']:>12,.2f}{' ':<11}║")
    print("╠══════════════════════════════════════════════════════════════════╣")
    print("║ WORKLOAD COMPARISON                                             ║")
    print(f"║   Fixed Avg Apps Running:             {str(wl['fixed_avg_apps_running']):<25}║")
    print(f"║   Managed Avg Apps Running:           {str(wl['managed_avg_apps_running']):<25}║")
    print(f"║   Fixed Container Pending Ratio:      {str(wl['fixed_container_pending_ratio']):<25}║")
    print(f"║   Managed Container Pending Ratio:    {str(wl['managed_container_pending_ratio']):<25}║")
    print("╚══════════════════════════════════════════════════════════════════╝")


def save_json_report(roi_results: dict, filepath: str):
    """Save results as JSON."""
    with open(filepath, "w") as f:
        json.dump(roi_results, f, indent=2, default=str)
    print(f"\nJSON report saved to: {filepath}")


def main():
    parser = argparse.ArgumentParser(
        description="EMR Managed Scaling ROI Calculator",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Compare two clusters
  %(prog)s --fixed-cluster j-ABC123 --managed-cluster j-DEF456 --days 7

  # Before/after on same cluster
  %(prog)s --cluster j-ABC123 --before-start 2026-05-01 --before-end 2026-05-07 \\
           --after-start 2026-05-08 --after-end 2026-05-14

  # Demo mode (no AWS access needed)
  %(prog)s --demo
        """,
    )

    # Two-cluster comparison mode
    parser.add_argument("--fixed-cluster", help="Cluster ID without managed scaling")
    parser.add_argument("--managed-cluster", help="Cluster ID with managed scaling")

    # Single-cluster before/after mode
    parser.add_argument("--cluster", help="Single cluster ID for before/after comparison")
    parser.add_argument("--before-start", help="Before period start (YYYY-MM-DD)")
    parser.add_argument("--before-end", help="Before period end (YYYY-MM-DD)")
    parser.add_argument("--after-start", help="After period start (YYYY-MM-DD)")
    parser.add_argument("--after-end", help="After period end (YYYY-MM-DD)")

    # Common options
    parser.add_argument("--days", type=int, default=7, help="Analysis period in days (default: 7)")
    parser.add_argument("--start-date", help="Custom start date (YYYY-MM-DD)")
    parser.add_argument("--end-date", help="Custom end date (YYYY-MM-DD)")
    parser.add_argument("--instance-type", default="r6g.8xlarge", help="Instance type for cost calc")
    parser.add_argument("--region", default="us-east-1", help="AWS region")
    parser.add_argument("--config", default="config.yaml", help="Config file path")
    parser.add_argument(
        "--output-format",
        choices=["console", "json", "csv", "html"],
        default="console",
        help="Output format",
    )
    parser.add_argument("--output-dir", default="reports", help="Output directory for reports")
    parser.add_argument("--demo", action="store_true", help="Run with mock data (no AWS needed)")

    args = parser.parse_args()
    config = load_config(args.config)

    # Demo mode
    if args.demo:
        print("=" * 60)
        print("  DEMO MODE - Using simulated data (no AWS access required)")
        print("=" * 60)
        fixed_metrics, managed_metrics = generate_demo_data()
        hours = args.days * 24
        calculator = ROICalculator(config)
        roi_results = calculator.calculate_roi(
            fixed_metrics, managed_metrics, hours, args.instance_type
        )
        period_str = f"Demo ({args.days} days simulated)"
        print_report(roi_results, period_str)
        return

    # Validate arguments
    if args.fixed_cluster and args.managed_cluster:
        mode = "two_cluster"
    elif args.cluster and args.before_start and args.after_start:
        mode = "before_after"
    else:
        parser.error(
            "Provide either --fixed-cluster and --managed-cluster, "
            "or --cluster with --before-start/--before-end/--after-start/--after-end, "
            "or --demo"
        )

    collector = EMRMetricsCollector(region=args.region)
    calculator = ROICalculator(config)

    if mode == "two_cluster":
        # Determine time range
        if args.start_date and args.end_date:
            start_time = datetime.strptime(args.start_date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            end_time = datetime.strptime(args.end_date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        else:
            end_time = datetime.now(timezone.utc)
            start_time = end_time - timedelta(days=args.days)

        hours = (end_time - start_time).total_seconds() / 3600
        period_str = f"{start_time.strftime('%Y-%m-%d')} to {end_time.strftime('%Y-%m-%d')}"

        print(f"\nAnalysis Period: {period_str} ({hours:.0f} hours)")
        print("-" * 60)

        # Get cluster info
        print("\n[1/4] Getting cluster information...")
        fixed_info = collector.get_cluster_info(args.fixed_cluster)
        managed_info = collector.get_cluster_info(args.managed_cluster)

        if fixed_info:
            print(f"  Fixed cluster: {fixed_info['name']} ({fixed_info['release']})")
        if managed_info:
            print(f"  Managed cluster: {managed_info['name']} ({managed_info['release']})")

        # Collect metrics
        print("\n[2/4] Collecting fixed cluster metrics...")
        fixed_metrics = collector.collect_all_metrics(args.fixed_cluster, start_time, end_time)

        print("\n[3/4] Collecting managed scaling cluster metrics...")
        managed_metrics = collector.collect_all_metrics(args.managed_cluster, start_time, end_time)

        # Calculate ROI
        print("\n[4/4] Calculating ROI...")
        roi_results = calculator.calculate_roi(
            fixed_metrics, managed_metrics, hours, args.instance_type
        )

        print_report(roi_results, period_str)

        # Save report
        if args.output_format == "json":
            import os
            os.makedirs(args.output_dir, exist_ok=True)
            filepath = os.path.join(args.output_dir, f"roi_report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json")
            save_json_report(roi_results, filepath)

    elif mode == "before_after":
        before_start = datetime.strptime(args.before_start, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        before_end = datetime.strptime(args.before_end, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        after_start = datetime.strptime(args.after_start, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        after_end = datetime.strptime(args.after_end, "%Y-%m-%d").replace(tzinfo=timezone.utc)

        hours = (after_end - after_start).total_seconds() / 3600
        period_str = f"Before: {args.before_start} to {args.before_end} | After: {args.after_start} to {args.after_end}"

        print(f"\nAnalysis: {period_str}")
        print("-" * 60)

        print("\n[1/3] Collecting 'before' metrics (no managed scaling)...")
        fixed_metrics = collector.collect_all_metrics(args.cluster, before_start, before_end)

        print("\n[2/3] Collecting 'after' metrics (with managed scaling)...")
        managed_metrics = collector.collect_all_metrics(args.cluster, after_start, after_end)

        print("\n[3/3] Calculating ROI...")
        roi_results = calculator.calculate_roi(
            fixed_metrics, managed_metrics, hours, args.instance_type
        )

        print_report(roi_results, period_str)


if __name__ == "__main__":
    main()
