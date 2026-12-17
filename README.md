# homelab-gitops

GitOps pentru clusterul Kubernetes din homelab (Proxmox, kubeadm, 1 control-plane + 2 workeri),
gestionat de ArgoCD cu modelul **app-of-apps**. VM-urile și nodurile sunt în Terraform,
în repo-ul [HomeLab](https://github.com/Antoniu12/HomeLab).

```
bootstrap/root.yaml          Application "root" -> apps/   (singurul aplicat manual)
apps/                        un Application ArgoCD per componentă
platform/                    ArgoCD, local-path, ingress-nginx, metrics-server, sealed-secrets
observability/               valori kube-prometheus-stack + Ingress Grafana
workloads/fitbit-scraper/    aplicația fitbit (Kustomize)
```

| Application | Sursă | Stare în cluster |
| --- | --- | --- |
| argocd | manifest oficial v3.6.6 | nou |
| sealed-secrets | chart sealed-secrets 2.22.0 | nou |
| local-path-provisioner | manifest upstream v0.0.37 | adoptat |
| metrics-server | chart metrics-server 3.14.0 | nou |
| ingress-nginx | chart ingress-nginx 4.15.1, release `ingress-nginx` | adoptat |
| kube-prometheus-stack | chart 90.1.0, release `prometheus-stack` + Ingress Grafana | adoptat |
| fitbit-scraper | Kustomize | adoptat parțial (Deployment nou cu replicas 0) |

Rămân în afara ArgoCD: Calico/tigera-operator (rețeaua de care depinde ArgoCD) și componentele kubeadm din `kube-system`.

## Bootstrap

```powershell
kubectl create namespace argocd
kubectl apply -k platform/argocd --server-side
kubectl -n argocd rollout status deploy/argocd-server
kubectl apply -f bootstrap/root.yaml
```

Parola inițială pentru utilizatorul `admin`:

```powershell
kubectl -n argocd get secret argocd-initial-admin-secret -o jsonpath="{.data.password}" | ForEach-Object { [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($_)) }
```

Application-urile copil au sync **manual**. Pentru fiecare: verifici diff-ul în UI, dai Sync,
apoi activezi auto-sync când diff-ul e curat. După adoptare nu mai rulezi `helm upgrade` din CLI.

## Secrete

Repo-ul e public, deci niciun `Secret` în clar. Secretele intră ca `SealedSecret`:

```powershell
kubectl -n fitbit-scraper get secret google-health-credentials -o yaml | kubeseal --format yaml > workloads/fitbit-scraper/sealedsecret.yaml
```

Apoi decomentezi `sealedsecret.yaml` în `workloads/fitbit-scraper/kustomization.yaml`.
Fă un backup al cheii controller-ului (`kubectl -n kube-system get secret -l sealedsecrets.bitnami.com/sealed-secrets-key -o yaml`)
și păstreaz-o în afara Git: fără ea, secretele criptate nu mai pot fi decriptate după o reinstalare a clusterului.

## De făcut după adoptare

- Persistență și limite pentru Prometheus/Grafana (blocul comentat din `observability/values.yaml`).
- NetworkPolicy și Pod Security Admission pe namespace-urile de aplicații.
- Migrare de la ingress-nginx (retras upstream în martie 2026) la Gateway API.
