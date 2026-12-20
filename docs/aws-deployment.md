# AWS deployment outline (OPTIONAL, not required for the project)

This is a written plan only. Nothing in the repository needs an AWS account, and none of it
has been deployed or tested on AWS. AWS resources cost money, so delete them after a demo.

## Option A: simplest (one EC2 instance, same Docker Compose file)
1. Launch an EC2 instance (Amazon Linux 2023 or Ubuntu 24.04, `t3.medium` with 4 GB RAM) with a 20 GB disk.
2. Security group: allow SSH (22) from your IP only, and 3000 (dashboard) from your IP only.
   Keep 8000/9090 closed or limited to your IP.
3. Install Docker and the Compose plugin, then `git clone` the repository.
4. `cp .env.example .env`, change `POSTGRES_PASSWORD` and `GRAFANA_ADMIN_PASSWORD`, then `docker compose up -d --build`.
5. Open `http://<instance-public-ip>:3000`.

Here Node Exporter monitors the EC2 instance itself, which is a real cloud host.

## Option B: managed services (shows the cloud-native mapping)

| CloudPulse component | AWS service |
|---|---|
| Kafka | Amazon MSK (or MSK Serverless) |
| PostgreSQL | Amazon RDS for PostgreSQL |
| Backend, collector, frontend containers | Amazon ECS on Fargate (or EKS using `k8s/`) |
| Container images | Amazon ECR |
| Prometheus | Amazon Managed Service for Prometheus, or Prometheus on ECS |
| Grafana | Amazon Managed Grafana (optional) |
| Secrets | AWS Secrets Manager (instead of `.env`) |
| Public access | Application Load Balancer in front of the frontend |

Steps in outline:
1. Push the three images to ECR (`docker build`, `docker tag`, `docker push`).
2. Create an RDS PostgreSQL instance and an MSK cluster in private subnets of one VPC.
3. Create ECS task definitions with the same environment variables as `.env.example`.
   Set `DATABASE_URL` from Secrets Manager and `KAFKA_BOOTSTRAP_SERVERS` to the MSK brokers.
4. Run the backend and frontend as ECS services behind an ALB, and the collector as a single-task service.
5. Extend GitHub Actions with a deploy job (build → push to ECR → update the ECS service) using OIDC credentials.

Out of scope for this project: Terraform/IaC, autoscaling, multi-AZ high availability, TLS certificates, and IAM hardening.
