# EMR Managed Scaling ROI Calculator

Measure resource utilization and cost savings **before and after** enabling EMR Managed Scaling on EMR 7.2 with Apache Spark.

## Overview

This tool compares two EMR clusters running the same workloads:
- **Cluster A (Baseline)**: Fixed capacity, no managed scaling
- **Cluster B (Managed Scaling)**: EMR Managed Scaling enabled

It pulls CloudWatch metrics and produces a savings report.

## Prerequisites

### IAM Permissions Required

The IAM role/user running this script needs the following permissions:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "CloudWatchMetricsRead",
      "Effect": "Allow",
      "Action": [
        "cloudwatch:GetMetricStatistics",
        "cloudwatch:GetMetricData",
        "cloudwatch:ListMetrics"
      ],
      "Resource": "*"
    },
    {
      "Sid": "EMRDescribe",
      "Effect": "Allow",
      "Action": [
        "elasticmapreduce:DescribeCluster",
        "elasticmapreduce:ListClusters",
        "elasticmapreduce:ListInstanceGroups",
        "elasticmapreduce:ListInstances"
      ],
      "Resource": "*"
    },
    {
      "Sid": "CostExplorerRead",
      "Effect": "Allow",
      "Action": [
        "ce:GetCostAndUsage",
        "ce:GetCostForecast"
      ],
      "Resource": "*"
    },
    {
      "Sid": "EC2PricingRead",
      "Effect": "Allow",
      "Action": [
        "pricing:GetProducts"
      ],
      "Resource": "*"
    }
  ]
}
```

### Python Requirements

- Python 3.9+
- boto3
- pandas (for report generation)

```bash
pip install -r requirements.txt
```

## Usage

### Quick Start

```bash
# Compare two clusters over the last 7 days
python emr_scaling_roi.py \
  --fixed-cluster j-XXXXXXXXXXXXX \
  --managed-cluster j-YYYYYYYYYYYYY \
  --days 7

# Compare with custom date range
python emr_scaling_roi.py \
  --fixed-cluster j-XXXXXXXXXXXXX \
  --managed-cluster j-YYYYYYYYYYYYY \
  --start-date 2026-05-01 \
  --end-date 2026-05-15

# Generate HTML report
python emr_scaling_roi.py \
  --fixed-cluster j-XXXXXXXXXXXXX \
  --managed-cluster j-YYYYYYYYYYYYY \
  --days 7 \
  --output-format html
```

### Single Cluster Before/After Analysis

If you enabled managed scaling on an existing cluster, compare time periods:

```bash
python emr_scaling_roi.py \
  --cluster j-XXXXXXXXXXXXX \
  --before-start 2026-05-01 \
  --before-end 2026-05-07 \
  --after-start 2026-05-08 \
  --after-end 2026-05-14
```

## Metrics Collected

| Metric | Purpose |
|--------|---------|
| `TotalNodesRunning` | Actual nodes provisioned (cost proxy) |
| `TotalNodesRequested` | Nodes requested by managed scaling |
| `YARNMemoryAvailablePercentage` | Cluster memory utilization |
| `ContainerPendingRatio` | Under-provisioning indicator |
| `AppsRunning` | Active applications |
| `AppsPending` | Queued applications |
| `CoreNodesRunning` | Core node count |
| `TaskNodesRunning` | Task node count |
| `IsIdle` | Idle detection |

## Output

The script generates:

1. **Console summary** — Quick savings overview
2. **CSV report** — Raw metrics for further analysis
3. **HTML report** (optional) — Visual comparison with charts
4. **JSON report** — Machine-readable results

### Sample Output

```
╔══════════════════════════════════════════════════════════════╗
║           EMR Managed Scaling ROI Report                     ║
╠══════════════════════════════════════════════════════════════╣
║ Analysis Period: 2026-05-01 to 2026-05-15 (14 days)         ║
╠══════════════════════════════════════════════════════════════╣
║ RESOURCE UTILIZATION                                         ║
║   Fixed Cluster YARN Utilization:     52.3%                  ║
║   Managed Scaling YARN Utilization:   78.6%                  ║
║   Utilization Improvement:            +26.3 pp               ║
╠══════════════════════════════════════════════════════════════╣
║ CAPACITY                                                     ║
║   Fixed Cluster Avg Nodes:            12.0                   ║
║   Managed Scaling Avg Nodes:          7.2                    ║
║   Node Reduction:                     40.0%                  ║
╠══════════════════════════════════════════════════════════════╣
║ COST SAVINGS                                                 ║
║   Fixed Cluster Weekly Cost:          $2,168.64              ║
║   Managed Scaling Weekly Cost:        $1,301.18              ║
║   Weekly Savings:                     $867.46 (40.0%)        ║
║   Projected Monthly Savings:          $3,469.84              ║
║   Projected Annual Savings:           $45,107.87             ║
╠══════════════════════════════════════════════════════════════╣
║ PERFORMANCE                                                  ║
║   Fixed Cluster Avg Job Duration:     12.4 min               ║
║   Managed Scaling Avg Job Duration:   11.8 min               ║
║   Performance Impact:                 -4.8% (faster)         ║
╚══════════════════════════════════════════════════════════════╝
```

## How It Works

1. Pulls CloudWatch metrics for both clusters over the analysis period
2. Calculates average nodes running (cost proxy)
3. Derives YARN utilization from `YARNMemoryAvailablePercentage`
4. Estimates cost using instance type pricing
5. Compares job completion times (if step data available)
6. Generates a comparison report

## Testing

```bash
# Run unit tests
pytest tests/ -v

# Run with mock data (no AWS access needed)
python emr_scaling_roi.py --demo

# Validate IAM permissions
python validate_permissions.py
```

## Project Structure

```
emr-managed-scaling-roi/
├── README.md
├── requirements.txt
├── emr_scaling_roi.py          # Main ROI calculator
├── validate_permissions.py      # IAM permission checker
├── config.yaml                  # Configuration (instance prices, etc.)
├── tests/
│   ├── test_roi_calculator.py
│   └── mock_data/
│       └── sample_metrics.json
└── reports/                     # Generated reports output
```

## References

- [AWS Blog: Reduce EMR cluster costs by up to 19%](https://aws.amazon.com/blogs/big-data/reduce-amazon-emr-cluster-costs-by-up-to-19-with-new-enhancements-in-amazon-emr-managed-scaling/)
- [AWS Blog: Introducing enhancements to Amazon EMR Managed Scaling (2025)](https://aws.amazon.com/blogs/big-data/introducing-enhancements-to-amazon-emr-managed-scaling/)
- [EMR Managed Scaling Documentation](https://docs.aws.amazon.com/emr/latest/ManagementGuide/emr-managed-scaling.html)
- [EMR Best Practices Guide](https://github.com/aws/aws-emr-best-practices)
- [EMR CloudWatch Metrics](https://docs.aws.amazon.com/emr/latest/ManagementGuide/UsingEMR_ViewingMetrics.html)

## License

MIT
