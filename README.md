# Homelab-K8S

GitOps for the homelab Kubernetes cluster (Proxmox, kubeadm, 1 control plane + 2 workers),
managed by ArgoCD using the **app-of-apps** pattern. The VMs and nodes live in Terraform,
in the [HomeLab](https://github.com/Antoniu12/HomeLab) repo.

```
bootstrap/root.yaml          "root" Application -> apps/   (the only file applied by hand)
apps/                        one ArgoCD Application per component
platform/                    ArgoCD, local-path, ingress-nginx, metrics-server, sealed-secrets
observability/               kube-prometheus-stack values + Grafana Ingress
workloads/fitbit-scraper/    the fitbit app (Kustomize)
```

| Application | Source | State in the cluster |
| --- | --- | --- |
| argocd | official manifest v3.6.6 | new |
| sealed-secrets | sealed-secrets chart 2.22.0 | new |
| local-path-provisioner | upstream manifest v0.0.37 | adopted |
| metrics-server | metrics-server chart 3.14.0 | new |
| ingress-nginx | ingress-nginx chart 4.15.1, release `ingress-nginx` | adopted |
| kube-prometheus-stack | chart 90.1.0, release `prometheus-stack` + Grafana Ingress | adopted |
| fitbit-scraper | Kustomize | partly adopted (new Deployment with replicas 0) |

Kept outside ArgoCD: Calico/tigera-operator (the network ArgoCD itself depends on) and the kubeadm components in `kube-system`.

## Bootstrap

```powershell
kubectl create namespace argocd
kubectl apply -k platform/argocd --server-side
kubectl -n argocd rollout status deploy/argocd-server
kubectl apply -f bootstrap/root.yaml
```

Initial password for the `admin` user:

```powershell
kubectl -n argocd get secret argocd-initial-admin-secret -o jsonpath="{.data.password}" | ForEach-Object { [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($_)) }
```

Child Applications sync **manually**. For each one: review the diff in the UI, click Sync,
then turn on auto-sync once the diff is clean. After adoption, stop running `helm upgrade` from the CLI.

## Secrets

This repo is public, so no plaintext `Secret` objects. Secrets go in as `SealedSecret`:

```powershell
kubectl -n fitbit-scraper get secret google-health-credentials -o yaml | kubeseal --format yaml > workloads/fitbit-scraper/sealedsecret.yaml
```

Then uncomment `sealedsecret.yaml` in `workloads/fitbit-scraper/kustomization.yaml`.
Back up the controller key (`kubectl -n kube-system get secret -l sealedsecrets.bitnami.com/sealed-secrets-key -o yaml`)
and keep it outside Git: without it, the sealed secrets can't be decrypted after a cluster rebuild.

## Fitbit dashboard

The dashboard (`observability/extras/dashboards/fitbit-health.json`) is adapted from
[arpanghosh8453/fitbit-grafana](https://github.com/arpanghosh8453/fitbit-grafana) and shipped as the
ConfigMap `grafana-dashboard-fitbit` (label `grafana_dashboard: "1"`), which the Grafana sidecar loads.
It expects an InfluxDB datasource with uid `fitbit-influxdb`. The datasource holds a password, so it is
a Secret labelled `grafana_datasource: "1"`, created outside Git (file kept locally, never committed):

```yaml
# fitbit-influxdb.yaml
apiVersion: 1
datasources:
  - name: Fitbit InfluxDB
    uid: fitbit-influxdb
    type: influxdb
    access: proxy
    url: http://192.168.1.42:8086
    user: grafana
    jsonData:
      dbName: FitbitHealthStats
      httpMode: GET
    secureJsonData:
      password: <grafana user password>
    editable: false
```

```powershell
kubectl -n observability create secret generic grafana-datasource-fitbit --from-file=fitbit-influxdb.yaml --dry-run=client -o yaml |
  kubectl label --local -f - grafana_datasource=1 -o yaml |
  kubeseal --format yaml > observability/extras/datasource-fitbit-sealedsecret.yaml
```

Then uncomment `datasource-fitbit-sealedsecret.yaml` in `observability/extras/kustomization.yaml`.
Without kubeseal, drop the last pipe and apply the Secret directly with `kubectl apply -f -`.

## After adoption

- Persistence and limits for Prometheus/Grafana (the commented block in `observability/values.yaml`).
- NetworkPolicies and Pod Security Admission on the app namespaces.
- Move from ingress-nginx (retired upstream in March 2026) to Gateway API.
