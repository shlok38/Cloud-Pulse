# Kubernetes manifests (OPTIONAL demonstration)

These manifests show how CloudPulse maps to Kubernetes objects. They are **not required**
for the project; the supported way to run it is Docker Compose (see the main README).
They have not been hardened: single replicas, `emptyDir` storage (data is lost on restart), a
demo secret in plain YAML, and no ingress or TLS.

| File | Contents |
|---|---|
| `00-namespace-config.yaml` | Namespace, ConfigMap (same variables as `.env.example`), demo Secret |
| `10-postgres-kafka.yaml` | PostgreSQL and single-node KRaft Kafka (Deployments + Services) |
| `20-monitoring.yaml` | Node Exporter DaemonSet, Prometheus Deployment and config |
| `30-apps.yaml` | Collector, backend, notifier (same image as backend) and frontend Deployments; frontend NodePort 30080 |

## Try it with minikube

```bash
minikube start
docker compose build                     # builds cloudpulse-mvp-{backend,collector,frontend}
minikube image load cloudpulse-mvp-backend:latest
minikube image load cloudpulse-mvp-collector:latest
minikube image load cloudpulse-mvp-frontend:latest
kubectl apply -f k8s/
kubectl -n cloudpulse get pods -w        # wait until all are Running/Ready (1-3 min)
minikube service frontend -n cloudpulse  # opens the dashboard
```

Clean up: `kubectl delete namespace cloudpulse` and `minikube stop`.

Notes:
- The backend and collector retry until Kafka and PostgreSQL are ready, so pods may restart
  or log warnings during the first minute. That is expected.
- Here Node Exporter uses `hostNetwork`, so network throughput is the node's real traffic.
  The Compose demo measures it differently (see the main README, Limitations).
