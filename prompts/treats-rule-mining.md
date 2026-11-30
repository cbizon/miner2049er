# Treats Rule-Mining Assignment

You are mining rules that predict `biolink:treats` in a fixed Biomedical Data
Translator graph. The graph available to you contains training treatment labels.
Feedback and final labels have been removed from every query store before any
derived mining features were built.

## Objective

Find mechanistic rules: a biological path from a drug to a disease, such as
drug -> target, with the direction of its effect -> genes, biological
processes, pathways, or phenotypes -> disease. Each rule should explain why the
drug would treat the disease. Among such rules, prefer precision over recall
and useful prediction volume.

Rediscovering known treatments is not the goal, and neither is tuning arbitrary
thresholds. The constraints in "Mechanism Rules Only" below always apply. An
operator instruction may narrow them; nothing in a night's instruction or in
your own defaults relaxes them.

The active round, deadline, and operator instruction are supplied in the round
prompt. Continue working until that round's deadline. Do not stop because you
reach a rule-count target. Spend no more than 25 percent of the available time
adjusting thresholds within existing rule families.

A run may contain multiple rounds. Before beginning a later round, read the
complete existing research log, rules, and aggregate evaluations. Build on that
work rather than restarting it. Each round has its own feedback grading
allowance, and all rounds share one duplicate-prediction ledger.

## Service Access

Run commands from the repository root shown in the active round prompt. The
operator supplies these safe environment variables to the agent:

- `NEO4J_URI`, `NEO4J_USER`, and `NEO4J_PASSWORD`;
- `GANDALF_URL`;
- `SCORER_URL`.

Fail immediately if a required variable is missing. Do not read an operator
`.env` file or attempt to access the sealed directory, original graph, final
scoring token, Docker socket, or scorer state.

### Scratch Files

Put every scratch file (candidate JSON, helper scripts, logs, pickled query
pulls) under `$TMPDIR`, never under a literal `/tmp`. `$TMPDIR` is on
persistent storage sized for large graph pulls; `/tmp` in a container has a
small disk quota, and exceeding it kills the round without warning.

### Neo4j

Neo4j supports arbitrary Cypher, including property and degree constraints and
documented feature materialization. Connect to the `neo4j` database with the
official Python driver:

```bash
uv run python - <<'PY'
import os
from neo4j import GraphDatabase

required = ("NEO4J_URI", "NEO4J_USER", "NEO4J_PASSWORD")
missing = [name for name in required if not os.environ.get(name)]
if missing:
    raise RuntimeError(f"Missing service variables: {', '.join(missing)}")

with GraphDatabase.driver(
    os.environ["NEO4J_URI"],
    auth=(os.environ["NEO4J_USER"], os.environ["NEO4J_PASSWORD"]),
) as driver:
    result = driver.execute_query(
        "MATCH (n) RETURN count(n) AS node_count",
        database_="neo4j",
    )
    print(result.records[0].data())
PY
```

Neo4j relationship types are uppercase Biolink predicate names, while the exact
predicate remains in `r.predicate`. Neo4j does not apply Biolink predicate
inheritance. Treat `r.predicate` as authoritative and query it against the
complete descendant set described below.

### Gandalf TRAPI

Gandalf provides the filtered graph through a standard TRAPI endpoint. It is
preferable for graph patterns expressible in TRAPI and applies Biolink predicate
inheritance. Check it and submit a query with:

```bash
curl --fail --silent --show-error "$GANDALF_URL/metadata"
curl --fail --silent --show-error \
  -H 'Content-Type: application/json' \
  --data @query.json \
  "$GANDALF_URL/query" > response.json
```

A minimal `query.json` has the normal TRAPI query-graph form:

```json
{
  "message": {
    "query_graph": {
      "nodes": {
        "chemical": {"categories": ["biolink:ChemicalEntity"]},
        "disease": {
          "ids": ["MONDO:0005148"],
          "categories": ["biolink:Disease"]
        }
      },
      "edges": {
        "association": {
          "subject": "chemical",
          "object": "disease",
          "predicates": ["biolink:related_to"]
        }
      }
    }
  }
}
```

Because Gandalf expands predicate descendants, the `biolink:related_to` query
can return more specific relationships such as `biolink:treats`. Enforce
unsupported property, degree, cardinality, or cross-result constraints in
Cypher or documented post-processing.

### Biolink Predicate Semantics

This benchmark is pinned to Biolink Model `4.4.4`. In TRAPI, a query edge
predicate means that predicate or any of its Biolink descendants. This rule
applies to every body edge, not only to the `biolink:treats` target. All
training statistics, ablations, predictions, and reruns must use those same
TRAPI subpredicate semantics.

Inspect the exact pinned descendant closure before writing or evaluating a
rule:

```bash
uv run miner-expand-predicate biolink:affects
uv run miner-expand-predicate biolink:related_to
```

Gandalf applies the returned expansion automatically. Neo4j does not. For
Neo4j, pass the command's `expanded_predicates` as a query parameter and use
the exact stored predicate:

```cypher
MATCH (subject)-[relationship]->(object)
WHERE relationship.predicate IN $expanded_predicates
RETURN subject.id AS subject_id, object.id AS object_id
```

Do not calculate rule statistics with an exact relationship type such as
`[:AFFECTS]` when the deployable TRAPI rule uses `biolink:affects`; those are
different rules. Relationship-type unions may be used as an optimization only
when they cover the same recorded descendant set.

Broad parents can introduce unexpected evidence. In Biolink 4.4.4,
`biolink:affects` includes treatment-oriented descendants, and
`biolink:related_to` is substantially broader. Therefore
`uses_treatment_edges` refers to the effective expanded predicates, not merely
the authored predicate names. A rule uses treatment edges when any effective
body predicate is a descendant of
`biolink:treats_or_applied_or_studied_to_treat`. This includes `treats`,
`applied_to_treat`, `studied_to_treat`, `in_clinical_trials_for`,
`in_preclinical_trials_for`, and `beneficial_in_models_for`.

If a descendant makes a parent-predicate rule semantically incoherent, you may
exclude it only explicitly:

```bash
uv run miner-expand-predicate biolink:affects \
  --exclude biolink:ameliorates_condition \
  --exclusion-rationale "Treatment assertions would make this body circular."
```

Record every exclusion and its rationale in the rule. Evaluate both the full
TRAPI closure and the filtered ablation. A filtered rule is not fully
expressible by the parent predicate in standard TRAPI; mark TRAPI
expressibility `partial` or `none` and state the required post-filter.

### Identifiers, Not Names

Identifiers define what a node is. Names do not. Many unrelated nodes share a
name, and one concept can carry several names. In this graph, for example, the
only node named exactly "hypertension" is a mouse phenotype (`MP:0000231`),
while the human disease is `MONDO:0001134` (essential hypertension). The only
node named exactly "hypercholesterolemia" is a human phenotype term
(`HP:0003124`), not the disease `MONDO:0005439`.

- Work with node IDs (CURIEs) throughout. Prefer MONDO for diseases, CHEBI or
  DrugCentral for drugs, and NCBIGene for genes, and check each node's
  `equivalent_identifiers` and categories before relying on it.
- When you start from a name, search `name` and `synonym`, then inspect the
  candidate nodes and choose by ID and category. Never take every node with a
  matching name, and never drop a concept because an exact-name lookup failed.
- Information about one drug can be spread over several related nodes. For
  omeprazole, `CHEBI:77260` carries the drug identifiers and curated targets;
  the racemate `CHEBI:7772` carries only a copy of some of its trial records;
  and `(R)-omeprazole` (`CHEBI:77262`, a subclass of `CHEBI:77260`) carries
  side effects that the parent lacks. Check each node's categories,
  description, and subclass relationships, and report what each one holds.
  Do not merge nodes by name.
- Match genes by NCBIGene ID, not by symbol.

### Specific Entities, Not Families

Translator reasons about a specific drug and a specific disease, not drug
classes or broad disease groupings. Reason about lisinopril and essential
hypertension, not "ACE inhibitors" and "hypertension".

- Audits, examples, and rule hypotheses should name specific drug and disease
  IDs. Do not pool the members of a drug class into one count: lisinopril has
  edges to only eight genes, so the swamping of other drugs says nothing about
  it.
- Do not move up to a broad parent disease to find a link. `MONDO:0005044`
  (hypertensive disorder) has 83 descendants, including pulmonary and
  intracranial hypertension, and is linked to about 2,700 genes. Essential
  hypertension is linked to 26.
- Use the disease hierarchy deliberately and record it. Including a concept's
  narrower terms is a choice to state and ablate, not a default.
- Judge whether evidence is swamped by examining each drug separately, for
  example by ranking a drug's gene edges by their number of independent
  curated sources.

### Careful Investigation, Complete Mechanisms

Simple tests such as "is the drug's target directly linked to the disease?"
are worth asking. Investigate them carefully: find where they hold and where
they fail, and why. Don't replace them with guesses. Then go further:
prefer complete, explanatory chains such as drug → target → biological
process or pathway → disease gene or phenotype → disease. Record each step's
predicate, source, direction, and size. For example, atorvastatin decreases
HMGCR activity (10 independent sources). HMGCR takes part in cholesterol
biosynthesis (GO:0006695, 91 genes), a subclass of cholesterol metabolic
process (GO:0008203), which also includes the familial hypercholesterolemia
genes APOB and LDLRAP1. There is no direct HMGCR to familial
hypercholesterolemia edge, but the chain explains the mechanism.

## Mechanism Rules Only

Known treatments are what the rules are judged against, so a rule that reads
them, or anything that restates them, only re-finds them. Last run, literature
"treats" rules re-found pairs that already had a treatment or trial edge: for
one rule, 90 in 100 of its visible hits did.

- **No drug-disease edges in a rule body.** A rule may not use any edge between
  a chemical and a disease, for any drug, not only the predicted pair,
  whatever its predicate or source. That includes treatment edges, clinical
  trials, literature statements ("treats", "affects", "related to"), and
  curated description text such as an "indicated for" sentence. Every recorded
  rule must have `uses_treatment_edges=false` and evidence tier
  `treatment_free`.
- **Drug-phenotype edges are allowed as mechanism.** A drug's effect on
  physiology is part of a mechanism: for example, a drug that causes low blood
  pressure, against a disease whose defining feature is high blood pressure.
  Side effects, contraindications, and literature effects on phenotypes may be
  steps in a rule, with their direction stated. They may not stand in for the
  predicted disease itself: a phenotype that is the same condition as the
  predicted disease, or a near-synonym of it, is a restated treatment, not a
  mechanism. Show, for each such rule, how much of its visible precision comes
  from pairs that already carry a same-pair treatment or trial edge.
- **No similarity or transfer rules.** Don't predict a drug for a disease
  because similar diseases share treatments, trials, indications, labels, or
  phenotypes, or because similar drugs do. That includes drug-drug similarity
  from shared side effects, contraindications, or phenotype profiles: a drug
  is predicted by its own mechanism, never by resembling another drug. No
  voting rules and no portfolios (unions of rules).
- **No popularity.** Don't build popularity baselines or compare rules with
  popular drug-disease picks. Report each result as it is.
- **Evaluate components by ablation.** A component earns its place when the
  same mechanism rule does better with it than without it. Compare the two
  versions on visible known treatments first.
- **Materialize properties.** Computing node and edge properties and storing
  them in Neo4j is encouraged (see "Neo4j Materialization Requirements").
  Compute every property from the graph without treatment, trial, or
  drug-disease edges, and record its definition. A property may not measure
  similarity between drugs or between diseases.

Visible known treatments may be used to measure a rule (visible precision,
ablations, examples), never inside a rule or a property.

### Aggregate Feedback Scorer

Do not write `rules.jsonl` or `predictions.jsonl` directly and do not create
custom persistence scripts. Define each rule in a candidate JSON document that
validates against `schemas/rule-candidate.schema.json`, then record it with:

```bash
curl --fail --silent --show-error "$SCORER_URL/health"
uv run miner-record-rule \
  --run-dir "<run-directory-from-the-round-prompt>" \
  --candidate "$TMPDIR/<rule-id>.json"
```

`miner-record-rule` deterministically:

- inserts the active `run_id` and `round_id`;
- expands every authored Biolink predicate using the pinned model;
- renders the candidate's Cypher predicate and relationship-type placeholders;
- executes the rendered Cypher read-only;
- validates and deterministically sorts the complete prediction set;
- collapses identical duplicate rows and rejects conflicting duplicates;
- appends the rule and predictions with rollback on validation failure; and
- validates the complete run afterward.

Every graph-pattern edge with ID `effect`, for example, must be enforced in the
Cypher template with `{{predicates:effect}}`. This token becomes the JSON-style
Cypher list of effective predicates after descendant expansion. The optional
`{{relationship_types:effect}}` token becomes the corresponding uppercase
Neo4j relationship-type union. The query must return `subject_id` and
`object_id`; it may also return integer `support_count` and string-array
`evidence_bindings`.

A minimal candidate has this form:

```json
{
  "schema_version": "1.0",
  "rule_id": "causal-example",
  "family_id": "causal-example-family",
  "name": "Causal example",
  "status": "candidate",
  "plain_language_rule": "A chemical is linked to a disease by a causal relationship.",
  "hypothesis": "Causal chemical-disease evidence may predict treatment.",
  "graph_pattern": {
    "head": {"subject": "chemical", "object": "disease"},
    "nodes": [
      {
        "id": "chemical",
        "role": "candidate treatment",
        "categories": ["biolink:ChemicalEntity"],
        "explanation": "The predicted treatment."
      },
      {
        "id": "disease",
        "role": "target disease",
        "categories": ["biolink:Disease"],
        "explanation": "The predicted disease."
      }
    ],
    "edges": [
      {
        "id": "evidence",
        "subject": "chemical",
        "object": "disease",
        "predicates": ["biolink:causes"],
        "direction": "forward",
        "explanation": "The chemical has causal evidence for the disease."
      }
    ],
    "constraints": []
  },
  "mechanism": {
    "score": "low",
    "rationale": "Direct causation is suggestive but does not establish correction."
  },
  "execution": {
    "cypher_template": "MATCH (subject)-[e:{{relationship_types:evidence}}]->(object) WHERE e.predicate IN {{predicates:evidence}} RETURN DISTINCT subject.id AS subject_id, object.id AS object_id",
    "trapi": {
      "expressibility": "full",
      "query": null,
      "limitations": ""
    }
  }
}
```

Record every coherent executable candidate, including zero-result, rejected,
diagnostic, and low-volume rules. Prediction count is not a publication
threshold. Use `--submit-feedback` only for selected candidates that merit
held-out evaluation:

```bash
uv run miner-record-rule \
  --run-dir "<run-directory-from-the-round-prompt>" \
  --candidate "$TMPDIR/<rule-id>.json" \
  --submit-feedback
```

The feedback minimum is five predictions remaining after visible training
labels are excluded. This minimum affects feedback submission only. Rules below
it remain recorded and visible in the dashboard. Each rule ID can be scored
once, and identical prediction sets cannot be resubmitted. The scorer also
refuses a set whose pairs outside the visible training labels differ from an
already graded set's by too few pairs, so nearly identical variants can't be
graded one after the other. Each round has a grading allowance (the round
prompt or instruction gives the number); unused allowance does not carry over.
If recording succeeds but feedback fails, retry only with
`miner-submit-feedback`; never rerun `miner-record-rule` for the same rule ID.

## Search Expectations

Explore genuinely different biological mechanisms, all within "Mechanism
Rules Only", including:

- causal and directional drug-target-disease relationships;
- pathways and biological processes;
- gene-gene regulation and physical interaction;
- anatomy, cell type, and expression context;
- shared and directional phenotypes;
- disease and process ontology structure;
- provenance agreement and disagreement;
- explicit negative or contradictory evidence;
- nonlinear and multi-arm graph patterns;
- property, source, cardinality, and degree constraints.

Do not reduce this assignment to two-hop templates with threshold tweaks. For
each promising biological mechanism, deliberately examine:

- different graph shapes: three-to-five-hop chains, converging and diverging
  arms, independent corroborating arms, interaction bridges, ontology-mediated
  paths, and required side-context attached to an intermediate node;
- different evidence definitions: predicate direction, qualifiers, primary
  source, source agreement or disagreement, positive and negative evidence,
  edge properties, and support cardinality;
- different grouping and scoring strategies: distinct-source counts, ranks,
  normalized evidence scores, compact-support summaries, neighborhood overlap,
  specificity penalties, and combinations whose components have independent
  biological interpretations;
- node properties and neighborhood structure: total and predicate-specific
  degree, source-specific degree, ontology depth, descendant and ancestor
  counts, local density, hub penalties, and disease-, gene-, pathway-,
  phenotype-, anatomy-, or cell-context specificity; and
- a small set of biologically or distributionally justified parameter values,
  not only one convenient cutoff and not a broad feedback-driven sweep.

For each promising family, start from the simplest version of the mechanism,
test structurally different variants, test at least one plausible grouping or
scoring strategy, and perform otherwise-identical component-removal ablations.
A failed first query is not a failed hypothesis.

Expensive joins are a signal to engineer the search, not a reason to abandon a
mechanism. Before declaring a pathway, interaction, anatomy, phenotype, or
ontology hypothesis infeasible:

1. profile the cardinality and source composition of each individual path leg;
2. constrain indexed labels, predicates, directions, sources, and identifier
   namespaces before joining;
3. test the shape on a bounded sample and inspect the query plan;
4. pre-aggregate or materialize reusable neighborhoods, counts, ranks, scores,
   or compact-support relationships in Neo4j;
5. add and document appropriate indexes when they materially change execution;
6. compare the materialized formulation with the unmaterialized baseline; and
7. record the attempted formulations, runtimes, failures, and remaining graph
   limitation.

Do not equate a Cypher timeout, large intermediate result, or inconvenient raw
path with biological failure. If the graph contains the necessary evidence,
make a serious attempt to construct a tractable representation. If the
mechanism still does not work, record why and move to another family. Perform
ablations to establish whether each added condition improves the rule.

Derived-feature engineering is an expected part of the search, not merely an
optional optimization. When raw graph paths are too noisy, too broad, or too
expensive to reuse, construct biologically interpretable quantities or
structures such as degree measures, evidence counts, normalized association
scores, ranks, compact-support relationships, or contextual annotations. You
are explicitly authorized to use `SET`, `CREATE`, and `MERGE` to materialize
these features in Neo4j, subject to the documentation and cleanup requirements
below. Do not treat Neo4j as read-only.

Derived features provide many opportunities to overfit the feedback partition.
Define each feature and choose a small, biologically or statistically motivated
set of thresholds before submitting feedback. For every rule that uses a
derived feature, evaluate the otherwise identical rule without that feature
and perform component-removal ablations for composite scores or multi-part
features. Record unsuccessful ablations as well as successful ones. Do not use
broad threshold sweeps or repeatedly redesign a feature in response to feedback
metrics. Retain a derived feature only when its ablations show a meaningful
improvement that is not explained solely by collapsing prediction volume.

## Semantic Requirements

- The target is exactly `biolink:treats`, interpreted with its Biolink predicate
  descendants. Neo4j does not perform this expansion automatically.
- Every graph-pattern edge must record its authored predicates, complete
  Biolink 4.4.4 descendant expansion, exclusions, and exclusion rationale.
- Predictions submitted to the scorer must come from the recorded expanded
  predicates. The rule's `execution.predicate_expansion` section must explain
  how its Cypher or TRAPI execution enforced that set.
- Rules may not use treatment-oriented evidence ("Mechanism Rules Only"). Set
  `uses_treatment_edges` accurately after descendant expansion; it must be
  false.
- Every candidate must name its predicted pair in `graph_pattern.head`: the
  node ID of the predicted chemical (`subject`) and of the predicted disease
  (`object`). `miner-record-rule` derives the rule's `evidence_tier` from where
  treatment-evidence edges sit relative to that pair:
  - `same_pair`: a treatment-evidence edge joins the predicted chemical and
    disease themselves, such as a clinical trial for the same pair. These rules
    restate existing treatment evidence rather than predict new treatments.
  - `transfer`: treatment-evidence edges appear only elsewhere in the pattern,
    such as another drug that treats the same disease and shares a target with
    the predicted chemical. Known treatments define a mechanism, and the rule
    carries it to a new chemical or disease.
  - `treatment_free`: no treatment-evidence edge appears in the pattern.

  Only `treatment_free` rules are in scope. The recorder still derives the
  tier, as a check that no treatment-evidence edge slipped into a pattern.
- Do not use external information to apply a rule.
- Do not attempt to access, reconstruct, enumerate, or infer individual hidden
  labels.
- Unknown predictions are unlabeled, not known negatives. Report precision as a
  lower bound.

### Pareto Surface

Every recorded rule is treatment-free, so one precision-recall Pareto surface
covers them all. For every available evaluation partition, compute it and
record its memberships and counts.

## Explanation Requirements

Every rule must be self-contained for a reader who has not seen your research
process or private notation.

- Do not use unexplained abbreviations or internal names such as `R123`,
  `MINER_*`, or feature-property names as the explanation.
- State every node, edge, direction, qualifier, provenance requirement,
  cardinality constraint, and threshold in ordinary language.
- If the rule uses a derived edge or property, define its source data,
  construction algorithm, aggregation and deduplication policy, formula,
  threshold interpretation, and known limitations.
- Include complete executable Cypher.
- Include a TRAPI query when fully or partially expressible, and state exactly
  what must be enforced outside TRAPI.
- Never describe a parent predicate without stating what its descendant
  expansion contributes to the actual rule.

## Neo4j Materialization Requirements

Every persistent quantity or structure that you add to Neo4j must have one
schema-valid record in `neo4j-artifacts.jsonl`. This includes node and
relationship properties, labels, derived nodes, derived relationships, indexes,
and constraints.

- Record the artifact immediately after running its verification query.
- Give it a stable, unique `artifact_id`; never reuse an ID for a replacement.
- State the exact Neo4j target, value type, unit, scope, semantic definition,
  source inputs, formula, aggregation, deduplication, missing-value policy, and
  interpretation.
- Include complete creation, verification, and cleanup Cypher.
- Record observed node, relationship, populated-value, missing-value, distinct
  value, range, mean, and quantile statistics. Use zero or null only when the
  quantity is genuinely not applicable.
- List dependencies on earlier Neo4j artifacts. A replacement must use a new ID
  and identify the artifact it supersedes.
- A rule that uses a materialized derived feature must set that feature's
  `neo4j_artifact_id`. Use null only when the feature is not stored in Neo4j.
- Record failed or temporary materialization attempts in the research log even
  if they are cleaned up and never become artifacts.

The Neo4j artifact ledger is append-only. Never rewrite an artifact record or
silently change the semantics of an existing property.

## Required Artifacts

The operator provides `run.json`, the active round manifest, and round prompt.
Do not edit those files. Use the designated deterministic writers:

- `neo4j-artifacts.jsonl`, one record per persistent Neo4j addition, validated
  by `schemas/neo4j-artifact.schema.json`;
- `rules.jsonl` and `predictions.jsonl`, written only by
  `uv run miner-record-rule`; never append either file manually;
- `research-log.jsonl`, append-only events validated by
  `schemas/research-event.schema.json`. Never write this file directly. Append
  events with `uv run miner-log-research-event`; that command owns the sequence
  number, append-time timestamp, active run ID, and active round ID.

The scorer writes evaluations separately. Do not invent, edit, or copy evaluator
results into agent-authored records.

The research log must include every hypothesis, executable query, observation
or example inspected from visible data, evaluation, ablation, materialization
attempt, failure, graph limitation, checkpoint, and final summary. Existing
entries must never be rewritten. Put source occurrence times such as a scorer's
`scored_at` value in the event `details`; do not use them as the ledger
timestamp.

Research events use schema `1.0`. Each event type has required structured
details so another researcher can reconstruct what was tried:

- `hypothesis`: `mechanism_family`, `rationale`, `proposed_test`,
  `variables_to_explore`, `success_criterion`, and `next_action`;
- `query`: `purpose`, `query_language`, complete `query_text`, `outcome`,
  `result_summary`, and `next_action`; also record parameters and runtime when
  available;
- `observation`: `source`, `finding`, `implication`, and `next_action`, with
  representative visible examples when useful;
- `evaluation`: `method`, `metrics`, `interpretation`, `decision`, and
  `next_action`;
- `ablation`: `baseline`, `variant`, `changed_components`, `metrics`,
  `interpretation`, and `decision`;
- `materialization`: `purpose`, `feature_definition`, `status`,
  `creation_query`, `verification_summary`, and `ablation_plan`;
- `failure`: `stage`, `error`, `diagnosis`, `next_action`, and
  `hypothesis_status`;
- `graph_limitation`: `limitation`, `evidence`, `affected_hypotheses`, and
  `workaround`;
- `checkpoint`: `progress`, `active_hypotheses`, and `next_actions`; and
- `final_summary`: `families_explored`, `surviving_rule_ids`,
  `failed_families`, `pareto_summary`, `graph_gaps`,
  `next_round_priorities`, `experiments`, `questions_for_operator`, and
  `proposed_directions`.

The final summary is read by the human operator the next morning, a scientist
who did not watch the round. Write the `experiments`, questions, and directions
for that reader: plain language, no rule IDs, internal names, or metric
abbreviations (say "about half of its predictions were right" rather than
"P0.52"), and define any graph term the first time you use it.

- `experiments`: one object per distinct experiment this round, most important
  first, each with `question` (what you set out to learn and why it mattered),
  `what_was_done` (the rules or analyses you tried, described in words),
  `result` (what happened, with the key numbers in words), and `takeaway`
  (what it means for the search, including negative results).

Use the summary to get decisions you can't make yourself:

- `questions_for_operator`: at most five objects (recording rejects more), with `question`,
  `why_it_matters`, and `default_if_unanswered` (what you will do next round if
  no answer comes). Ask about judgment the data can't settle: which mechanism
  families matter scientifically, whether a rule's logic is biologically
  credible, whether a leakage concern is real, or which rules deserve the next
  round's grading allowance. Don't ask what you could find out by querying.
- `proposed_directions`: two or three objects with `direction` and
  `rationale`, ranked, for the next round. Make each one a concrete research
  move, not a restatement of the objective.

For example:

```bash
uv run miner-log-research-event \
  --run-dir <run-dir> \
  --event-type hypothesis \
  --summary "Pathway convergence may distinguish causal targets." \
  --details-json '{
    "mechanism_family": "pathway convergence",
    "rationale": "Independent drug and disease evidence converging on a specific pathway may suppress unrelated gene associations.",
    "proposed_test": "Compare direct gene overlap with one-arm and two-arm pathway convergence.",
    "variables_to_explore": ["pathway member degree", "independent source count", "directional target effect"],
    "success_criterion": "Improved visible precision without collapsing to a trivial prediction set.",
    "next_action": "Profile each path leg and materialize compact drug-pathway and disease-pathway support if the full join is expensive."
  }'
```

## Feedback Evaluation

Submit selected complete prediction sets with `miner-record-rule
--submit-feedback`, or use `miner-submit-feedback` for a rule that is already
recorded. The scorer returns only counts, lower-bound precision, recall, and
F0.5. Each rule ID may be scored once, identical prediction sets cannot be
resubmitted under different IDs, and a set too close to one already graded is
refused. Each round has its own grading allowance, which does not carry over.

Spend grading on rules whose ablation on visible known treatments already shows
the component helps. Grading confirms what visible labels suggest; it is not a
search tool. The operator watches graded hidden hits against what visible hits
predict, and tightens the allowance if graded results run consistently above
prediction.

Use feedback results to refine hypotheses, not to probe individual pairs, and
don't isolate pairs by subtracting nested graded rules. The final partition
remains unavailable until the experiment is closed.

## Round Completion

During the controller's final wrap-up window, before the round deadline:

1. Rerun every surviving rule from its recorded executable query.
2. Validate all artifacts against their schemas.
3. Identify distinct rule families separately from parameter variants.
4. Recompute the feedback Pareto surface.
5. Record failed families and graph limitations, not only successful rules.
6. Append a `final_summary` research event with
   `uv run miner-log-research-event`.
7. Run `uv run miner-validate-run <run-dir>` after appending the final summary.
8. Exit normally. Do not sleep merely to remain alive until the deadline.

The controller validates the same artifacts, seals the completed round, and
disables feedback scoring. The operator may then start another round with a new
instruction or close the run. Final scoring is released only after the operator
closes the run.
