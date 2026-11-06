# knowledge: the code graph of this repository

A Spanner property graph of this repository (Cymbal Store: `shop/{common,api,worker,web}`, ported
from the SAKURA edition of agentic-sre), built by codedoc_python: the code, the runtime topology
that the code declares (FastAPI routes, Cloud Tasks targets, external resources; the LangGraph
tables stay empty because Cymbal Store has no graph), and the git history. Every commit pushed to `main` is indexed as one complete snapshot.
This directory holds the codedoc image recipe, the re-index driver (`shop_knowledge.reindex`), the
ID helpers (`shop_knowledge.ids`), and the incident writer and readers
(`shop_knowledge.incidents`: `record_incident`, `similar_incidents`, `nearest_snapshot`).

## What the graph holds

| | |
|---|---|
| Database | `projects/<PROJECT_ID>/instances/sre-knowledge/databases/shop-graph` (`<PROJECT_ID>` is the Google Cloud project of the demo; `infra/` outputs it as `knowledge_database`) |
| Property graph | `code_graph_a` (codedoc's default, so the skills' recipes run unchanged) |
| Embedding model | `HistoryEmbedding`, called through `ML.PREDICT` |
| Test database | `shop-graph-test`: disposable, integration tests may wipe its tables |

codedoc defines 14 node tables and 28 edge tables; every table is a label of the graph.

| Group | Repo of its rows | Node tables | Edge tables |
|---|---|---|---|
| Code | the snapshot | `Files`, `Classes`, `Methods`, `Modules`, `Directories` | `FileImports`, `FileDependsOn`, `ClassInherits`, `MethodCalls`, `PossiblyCalls`, `FileDefinesClass`, `ClassDefinesMethod`, `FileBelongsToModule`, `DirContainsFile` (`CrossRepoRef` and `CrossRepoCalls` stay empty: one repository) |
| Framework layer | the snapshot | `LgGraphs`, `LgNodes`, `LgStateKeys`, `ApiRoutes`, `Resources` | `LgGraphHasNode`, `LgEdges`, `LgNodeRuns`, `LgNodeInvokesGraph`, `LgNodeReadsKey`, `LgNodeWritesKey`, `RouteHandledBy`, `MethodEnqueuesTo`, `MethodUsesResource` |
| History | `agentic-ecommerce` | `Commits`, `PullRequests`, `Issues` | `CommitModifiesFile`, `CommitModifiesClass`, `CommitModifiesMethod`, `CommitInPullRequest`, `PullRequestClosesIssue` |
| Incidents | `agentic-ecommerce` | `Incidents` (written by Phase 4, never by codedoc) | `IncidentCausedBy`, `IncidentFixedBy`, `IncidentInvolves` |

The framework layer holds only facts that are literal in the code. The schema, with the meaning of
every column, is the gql skill's `references/schema.md`; the image carries the skills at
`/opt/codedoc/.agents/skills/{gql,impact,setup,analysis}`. Edge tables have no `repo` column: reach
them through their end nodes.

**Scope decision: the Japanese wiki stays local.** Snapshots come from `generate graph` without the
wiki track, so the `summary` columns of `Files`, `Directories` and `Modules` are empty, there are no
topics, and the summary recipes (F4, C7, C8) return nothing. `run-reindex.sh wiki <sha>` writes the
Japanese wiki to `$KNOWLEDGE_WORK/out/repos/agentic-ecommerce/index.md` on the dev VM, for people to read.
It is not in git and not in the graph, and nothing refreshes it on merge: it costs Gemini calls per
file, and the graph's readers need topology and history, not prose.

## Snapshots

- **Name:** `agentic-ecommerce@<first 12 hex digits of the SHA>`, the `repo` of every code and framework
  row of that commit. `Commits.snapshot` holds this name once the snapshot is complete, and is empty
  before.
- **Lookup:** cookbook H1 (`nearest_snapshot` runs the same query) gives the commit's own snapshot
  when it is complete, else the nearest complete snapshot of a first-parent ancestor. `@sha` may be
  the full SHA or its first 12 characters (`Commits.short_sha`).
- **Timing:** a re-index writes the commit's `Commits` row first, about 5 s after it starts. The
  snapshot, its mark and its `CommitModifies*` edges (cookbook H2 to H5) appear only when the
  snapshot is complete. Until then, read code facts from H1's snapshot, and poll
  `SELECT snapshot FROM Commits WHERE repo = 'agentic-ecommerce' AND sha = @sha` (or call
  `reindex.snapshot_complete(sha)`).

Measured on 2026-11-03 on the dev VM, indexing `main` (49 Python files, 101 classes, 427 methods)
with `run-reindex.sh index` into `shop-graph-test`, on the same instance (image
`codedoc:8f7a9dafcf8f`):

| Step | Seconds |
|---|---|
| 1 `codedoc history` (the `Commits` rows) | 5.1 |
| 2 `export` (`git archive` of the SHA) | 0.0 |
| 3 `clear` (local checkpoint) | 0.0 |
| 4 `codedoc forget` (rows of an earlier attempt) | 4.6 |
| 5 `codedoc generate graph` (pyright 50.9, embeddings 8.4) | 65.3 |
| 6 `codedoc history --indexed` (the mark and `CommitModifies*`) | 4.3 |
| 7 `codedoc validate` | 5.5 |
| Total | 84.8 (90 wall-clock, with container start) |

A run for a SHA whose snapshot is already complete runs step 1 only (5.2 s). In CI, add the pull of
the image (about 1 GB unpacked). The time grows with the code, mostly in pyright.

## Commands

Run from anywhere inside a checkout; Docker and gcloud credentials are needed.

```
knowledge/run-reindex.sh setup               # codedoc setup spanner --skip-instance (idempotent)
knowledge/run-reindex.sh check               # git works on the mounted checkout: prints HEAD
knowledge/run-reindex.sh index SHA [--force] # one snapshot; a complete one only refreshes history
knowledge/run-reindex.sh wiki SHA            # the Japanese wiki, into $KNOWLEDGE_WORK
knowledge/run-reindex.sh forget REPO [--yes] # delete one repo's rows; asks unless --yes
```

- **`index SHA --force`** rebuilds a complete snapshot. Like every rebuild, it runs
  `forget agentic-ecommerce@<sha12> --yes` (step 4 above) before `generate graph`: that deletes the
  snapshot's nodes and every edge that touches them, and clears its mark, without a prompt. The
  rebuild writes codedoc's rows again, but not the `IncidentInvolves` edges that pointed into the
  snapshot.
- **Environment:** `KNOWLEDGE_WORK` (default `$HOME/.cache/agentic-ecommerce-knowledge`, outside any
  repo), `SPANNER_DATABASE` (for example `shop-graph-test`; default `shop-graph`), and
  `GITHUB_TOKEN`. Without a token, `history` prints one `GitHub skipped` line and writes git's rows
  only. Settings are in `codedoc.env`, which holds no secret.
- **Mounts:** the checkout's root on `/src` (read-only), git's common directory at its own absolute
  path (read-only: a worktree's `.git` file points there by that path), and `$KNOWLEDGE_WORK` on
  `/work`. Git trusts the checkout through `GIT_CONFIG_*` variables (`safe.directory=*`) set for each
  child process; nothing writes a git config file. When a run ends, also after a failure, `/work`
  goes back to the host user.
- **Credentials:** locally, `~/.config/gcloud` (read-only) with
  `GOOGLE_CLOUD_QUOTA_PROJECT=<PROJECT_ID>`; in CI, the file named by
  `GOOGLE_APPLICATION_CREDENTIALS`, without a quota project.
- **Rebuilding the image** (after a change in codedoc_python, which is vendored in this repository
  from the codedoc monorepo): `CODEDOC_REPO=<monorepo path> knowledge/build-codedoc-image.sh
  <ref>`. It builds from `git archive <ref> codedoc_python`, tags the image with the
  ref's 12-character SHA, pushes it to `asia-northeast1-docker.pkg.dev/<PROJECT_ID>/knowledge/codedoc`
  and writes the reference to `codedoc-image.txt`; commit that file. Pushing needs
  `gcloud auth configure-docker asia-northeast1-docker.pkg.dev` once. Snapshots already written keep
  the facts of the codedoc that wrote them; `index SHA --force` rebuilds one.
- **Tests:** `uv run pytest -m "not integration" -q`; against the live snapshot
  `SRE_IT=1 KNOWLEDGE_SHA=$(git rev-parse main) GOOGLE_CLOUD_QUOTA_PROJECT=<PROJECT_ID> uv run pytest tests/test_graph_it.py -q`;
  and the incident writer and readers against `shop-graph-test`,
  `SRE_IT=1 GOOGLE_CLOUD_QUOTA_PROJECT=<PROJECT_ID> uv run pytest tests/test_incidents_it.py -q`
  (after each test, it empties the seven tables the tests touch).

### Reading a re-index log

- `[reindex] k/n <step>` starts a step, and `[reindex] k/n <step>: <seconds>s` ends it. A failed
  step prints `failed with exit N`, and the run exits with that code.
- `[History] … (0 indexed)` means the commit rows are written; `(1 indexed)` after step 6 means the
  snapshot is marked complete.
- `[Phase 10] Embedded n/n classes` should show the same n twice; files and modules show `0/0`
  (no summaries in snapshots). A `[Phase 10] WARNING` line means some embeddings failed although the
  run is green: Phase 10 only logs failed batches. Rebuild with `index SHA --force`.
- Every `validate` orphan line should end in `OK`.

## Recovery

A SHA whose re-index failed, or never ran, is indexed with `knowledge/run-reindex.sh index <sha>`
from any checkout that has the commit (with its history: `history` refuses a shallow clone). An
incomplete snapshot is rebuilt after its local checkpoint and its rows are cleared; a complete one is
never rebuilt without `--force`, so incident links into it survive. Run this only while no `reindex`
workflow runs: the workflow's concurrency group does not cover local runs, and two overlapping
`history` writes can clear a mark the other run just set.

## SHAs that Cloud Run serves

`reindex.yml` indexes only the pushes to `main` made after it exists, so a commit that Cloud Run
serves can have no snapshot of its own; `nearest_snapshot` then returns an ancestor's snapshot or
`None`. Index each served SHA once, under the conditions of Recovery (a checkout with the commits
and their history, no `reindex` workflow running):

1. Collect the distinct `commit-sha` labels (12 hex digits, set by `scripts/deploy.sh`) of the three
   services. While a service splits its traffic, the label of each revision
   in its `status.traffic` counts too: `gcloud run revisions describe <revision>` with the same
   flags and format.

```
for s in shop-web shop-api shop-worker; do
  gcloud run services describe "$s" --region asia-northeast1 --project <PROJECT_ID> \
    --format='value(metadata.labels.commit-sha)'
done
```

2. For each distinct label, resolve the full SHA and index it:

```
sha=$(git rev-parse --verify "<label>^{commit}")
knowledge/run-reindex.sh index "$sha"
```

3. Check that `nearest_snapshot` returns the commit's own snapshot, `agentic-ecommerce@<label>`. An
   ancestor's snapshot or `None` means the run did not complete: read its log (Reading a re-index
   log) and run step 2 again.

```
(cd knowledge && GOOGLE_CLOUD_QUOTA_PROJECT=<PROJECT_ID> uv run python -c '
import sys
from google.cloud import spanner
from shop_knowledge.incidents import nearest_snapshot
db = spanner.Client(project="<PROJECT_ID>", disable_builtin_metrics=True).instance("sre-knowledge").database("shop-graph")
print(nearest_snapshot(db, sys.argv[1]))' "$sha")
```

## Free trial

- `sre-knowledge` is a free trial instance (10 GB, at most 5 databases, no backups). It expires on
  2027-01-31 20:46 UTC (`freeInstanceMetadata.expireTime`). Then it stops serving, so re-index runs
  and the graph's readers fail, and 30 days later (about 2027-03-02) Google deletes it with its data
  unless it is upgraded; drop protection does not stop that
  ([free trial instances](https://docs.cloud.google.com/spanner/docs/free-trial-instance)).
- After that deletion, remove the instance, both databases and `indexer_user` from
  `infra/knowledge.tf`, and `terraform state rm` any of them still in the state. While they stay in
  the configuration, every shared plan shows them as additions, and a second free instance cannot be
  created in this project. Remove the outputs `knowledge_database` and `knowledge_test_database`
  from `infra/outputs.tf` along with them: both refer to the instance and the databases.
- **Upgrade decision (needs the user's consent):** Enterprise edition, 100 processing units in
  `asia-northeast1`, costs about $117/month (Spanner pricing, rates effective 2026-11-01, checked
  2026-11-02). It is done outside Terraform:
  `gcloud spanner instances update sre-knowledge --instance-type=provisioned --project <PROJECT_ID>`
  ([quickstart](https://docs.cloud.google.com/spanner/docs/free-trial-quickstart)), then
  `--processing-units=100` if needed. `ignore_changes` in `infra/knowledge.tf` keeps plans clean
  afterwards.

## Storage

- **Per snapshot** (measured 2026-11-03, one snapshot in `shop-graph`): 2,343 rows (675 nodes,
  1,668 edges) holding 0.91 MB of row data, 0.62 MB of it the 768-float embeddings of the 101 classes.
  Row data counts the UTF-8 bytes of each string, 8 bytes per integer and 8 per embedding element;
  Spanner's keys, versions and encoding come on top.
- **Spanner's own size figures read 0 on this free trial instance.** On 2026-11-03,
  `SPANNER_SYS.TABLE_SIZES_STATS_1HOUR` held one `unknown_table_name` row with 0 bytes for every
  hour, also for the full hour after the snapshot was written (02:00 to 03:00 UTC), and the Cloud
  Monitoring metric `spanner.googleapis.com/instance/storage/used_bytes` was 0 for both databases.
  Until they report, estimate the size as the number of snapshots times the size of one, and
  measure one snapshot again when the code has grown.
- **Cap:** 10 GB. Each push adds one full snapshot, and nothing is pruned automatically.
- **Retention rule:** once the database passes 7 GB, `forget` the oldest snapshots, but keep the
  newest 50 and every snapshot that an `IncidentInvolves` edge points into. Forgetting a snapshot
  also drops its `CommitModifies*` edges and its mark.

Database size, as Spanner reports it (hourly averages, kept 30 days;
[table sizes statistics](https://docs.cloud.google.com/spanner/docs/introspection/table-sizes-statistics)),
and the number of snapshots:

```sql
SELECT SUM(used_bytes) AS bytes FROM SPANNER_SYS.TABLE_SIZES_STATS_1HOUR
WHERE interval_end = (SELECT MAX(interval_end) FROM SPANNER_SYS.TABLE_SIZES_STATS_1HOUR)
```

```sql
SELECT COUNT(*) AS snapshots FROM Commits WHERE repo = 'agentic-ecommerce' AND snapshot <> ''
```

Snapshots the rule may forget: marked commits older than the newest 50 marked ones, whose snapshot
holds no method that an incident involves (`IncidentInvolves` points into a snapshot's `Methods`):

```sql
SELECT c.snapshot, c.sha, c.position
FROM Commits c
WHERE c.repo = 'agentic-ecommerce' AND c.snapshot <> ''
  AND c.position < (SELECT MIN(n.position)
                    FROM (SELECT position FROM Commits
                          WHERE repo = 'agentic-ecommerce' AND snapshot <> ''
                          ORDER BY position DESC LIMIT 50) n)
  AND NOT EXISTS (SELECT 1 FROM IncidentInvolves i JOIN Methods m ON m.method_id = i.method_id
                  WHERE m.repo = c.snapshot)
ORDER BY c.position
```

Then `knowledge/run-reindex.sh forget agentic-ecommerce@<sha12> --yes` for each, oldest first.

## Data residency

- **Google Cloud storage stays in `asia-northeast1`:** Spanner (`regional-asia-northeast1`) and
  Artifact Registry (`knowledge`, `asia-northeast1`).
- **ML processing** uses `text-multilingual-embedding-002` for every embedding (Phase 10 code
  embeddings and the `HistoryEmbedding` model) and `gemini-3.5-flash` for the wiki, both at
  `asia-northeast1`. Both are marked "Yes" for Japan in Google's
  [data residency table](https://docs.cloud.google.com/gemini-enterprise-agent-platform/resources/data-residency).
  codedoc's default `text-embedding-005` is not used, because that table gives it no Japan
  commitment.
- `ML.PREDICT` calls Vertex AI as the Spanner service agent, which holds `roles/aiplatform.user`
  (`infra/knowledge.tf`).
- The re-index job itself runs on a GitHub-hosted runner, where the repository already lives.

## Clean deletion

1. In `infra/knowledge.tf`, remove `prevent_destroy`, set `deletion_policy = "DELETE"` on the
   instance and `enable_drop_protection = false` on the databases, and apply that. The plan shows
   only those two in-place changes.
2. Only then can Terraform delete the instance, the databases and the images: remove the knowledge
   resources from the configuration and the four knowledge outputs (`knowledge_database`,
   `knowledge_test_database`, `codedoc_indexer_sa`, `knowledge_image_repo`) from
   `infra/outputs.tf`, and apply; or `terraform destroy` for the whole stack. A free trial instance
   cannot be created again in this project.
3. `rm -rf "$KNOWLEDGE_WORK"`. The codedoc_python branch stays in the local monorepo; it was never
   pushed.

## Reader roles (Phase 4)

- Readers: `roles/spanner.databaseReader` on the database and `roles/mcp.toolUser` on the project
  ([MCP servers](https://docs.cloud.google.com/mcp/manage-mcp-servers)).
- Incident writers: `roles/spanner.databaseUser` on the database.
- Whether `roles/spanner.databaseReader` alone may run `ML.PREDICT` is not documented; check it
  with the reader account.
