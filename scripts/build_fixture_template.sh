#!/usr/bin/env bash
# Builds the fixture workflow into the template, knowledge and checkout trees the test stack mounts.
# The mounted directories are emptied and refilled, never replaced, so their bind mounts stay valid.
set -euo pipefail

repo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
src_dir="$repo_root/tests/integration/fixtures/workflow"
out_root="$repo_root/data"

work_dir=$(mktemp -d)
trap 'rm -rf "$work_dir"' EXIT

cp -R "$src_dir/." "$work_dir/"

# The make_network rule copies this committed fixture instead of depending on
# pypsa. One source of truth with the e2e suite.
mkdir -p "$work_dir/data"
cp "$repo_root/e2e/fixtures/network.nc" "$work_dir/data/network.nc"

git -C "$work_dir" init --quiet -b main
git -C "$work_dir" add --all
# Fixed dates so a rebuild yields the same commit SHA.
GIT_AUTHOR_DATE="2000-01-01T00:00:00Z" \
GIT_COMMITTER_DATE="2000-01-01T00:00:00Z" \
git -C "$work_dir" \
  -c user.name="pypsa-app fixtures" \
  -c user.email="fixtures@pypsa-app.invalid" \
  commit --quiet -m "fixture workflow"
fixture_sha=$(git -C "$work_dir" rev-parse HEAD)

# The template tree, a depth-1 detached checkout of the fixture commit.
template_dir="$out_root/fixture-templates/fixture-workflow"
mkdir -p "$(dirname "$template_dir")"
rm -rf "$template_dir"
git init --quiet "$template_dir"
git -C "$template_dir" fetch --quiet --depth 1 "file://$work_dir" "$fixture_sha"
git -C "$template_dir" checkout --quiet --detach FETCH_HEAD

# A writable full checkout of the same commit for the slurm-local suite, emptied, never removed.
checkout_dir="$out_root/fixture-checkout"
mkdir -p "$checkout_dir"
find "$checkout_dir" -mindepth 1 -delete
git clone --quiet --no-hardlinks "file://$work_dir" "$checkout_dir"
git -C "$checkout_dir" remote remove origin

knowledge_dir="$out_root/fixture-knowledge"
# Emptied, never removed: the app bind-mounts this directory itself.
mkdir -p "$knowledge_dir"
find "$knowledge_dir" -mindepth 1 -delete
cp -R "$repo_root/src/knowledge/base/." "$knowledge_dir/"
model_dir="$knowledge_dir/models/fixture-workflow"
mkdir -p "$model_dir"
cat > "$model_dir/model.yaml" <<YAML
schema: 1
id: fixture-workflow
display_name: Fixture workflow
status: curated
card:
  description: The integration fixture workflow, bound to a packed template.
  repository: https://fixtures.invalid/workflow.git
  documentation: https://fixtures.invalid/workflow.git
  license: MIT
  model_class: capacity expansion
  scope: Europe
  resolution: national
  sectors:
  - power
  currency: EUR
  maintainers:
  - pypsa-app fixtures
workflow:
  repository: https://fixtures.invalid/workflow.git
  pinned_ref: $fixture_sha
  retrieved_inputs:
  - data/
  config:
    defaults:
    - config/config.default.yaml
    installed:
    - config/config.yaml
    schema_file: config/schema.default.json
  run:
    targets:
    - results/output.txt
    verify:
      prepared: results/output.txt
      solved: results/output.txt
    base_config: {}
    run_dir:
    - run.name
  specs:
    keys:
    - countries
    min_nodes_all_countries: 40
    single_horizon_overnight: true
    sectors:
    - power
    config_paths:
      sectors: sector
YAML

echo "fixture sha -> $fixture_sha"
echo "fixture template -> $template_dir"
echo "fixture checkout -> $checkout_dir"
echo "fixture knowledge -> $knowledge_dir"
