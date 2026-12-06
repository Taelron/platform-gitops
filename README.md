# platform-gitops

What Argo CD and Kargo deploy on the Taelron Platform: the cluster
definitions, shared's own services, the services of test and demo, and the
client tenants. The rules are those of the baseline GitOps with Argo CD and
Kargo, and Platform Design Decisions 6 and 15 (Linear, project Taelron
Platform).

## Layout

```
clusters/<name>/      shared, test, demo: Cluster API objects (Cluster,
                      RKE2ControlPlane, LibvirtCluster, LibvirtMachineTemplate),
                      applied to the mgmt cluster (Rancher, Turtles, CAPRKE2,
                      CAPLV); shared's once by AAP, test and demo through
                      their Kargo stages (an AAP job applies them)
bootstrap/            the root application (M5)
shared/<service>/     shared's own services, from main (M5)
platform/release.yaml the platform release's numbers (RKE2, chart versions,
                      image digests); a release is cut by hand, Actions ->
                      release, and tagged platform-<YYYY.M.N> (M5)
platform/apps/        the app of apps of a stage: one Argo CD Application per
                      service of its catalogue (values.yaml), at the release's
                      versions (M5)
platform/<service>/   services of test and demo, one values file per stage (M5)
tenants/<client>.yaml one file per client (M7)
kargo/platform/       Kargo project platform: release tags to test, then demo
```

## Rules

- Two paths, never mixed: shared's services and shared's cluster definition
  from `main`; everything in test and demo, their clusters included, only
  through Kargo, which writes `stage/test` and `stage/demo`. Never commit to
  `stage/*`.
- The platform is versioned by releases: a release file goes test, then demo.
  A patch is a new release file, never a change to a merged one.
- Charts at an exact version, images by digest.
- No Secret in Git. A cluster's datastore Secret and CAPLV's SSH key are made
  on mgmt by `platform-infra` (role `k3s_rancher`) from SSM and the host;
  cluster and app secrets come from OpenBao through External Secrets.
- Deleting a cluster's files deletes its VMs (CAPLV) but not its database.
- Public repository: no client names, no internal addresses beyond the
  platform's own `192.168.x` design.

## Checks

`.github/workflows/check.yml`, on every pull request: every YAML file parses,
and none is a `Secret`.
