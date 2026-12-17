/** The case panel, opened beside the batch grid: expectations, history across batches and the branch tree. */
import type { ReactNode } from "react";
import { Link, useLocation } from "react-router";
import { Term } from "@/components/Term";
import { EmptyState, ErrorState, LoadingState } from "@/components/states";
import { Badge } from "@/components/ui/badge";
import { ApiError, type BranchView, type CaseView, type TrialView } from "@/lib/api/client";
import { useBatchTrials, useCase } from "@/lib/api/queries";
import { formatTimestamp } from "@/lib/format";
import { trialLabel } from "@/lib/trial";
import { batchHref, useSegmentParam } from "@/lib/segment";

const sessionHref = (id: string) => `/sessions/${encodeURIComponent(id)}`;

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-2">
      <h3 className="text-xs font-medium text-muted-foreground">{title}</h3>
      {children}
    </section>
  );
}

function Expectations({ detail, trials }: { detail: CaseView; trials: TrialView[] }) {
  const expect = Object.entries(detail.expect ?? {});
  const mustNot = detail.must_not ?? [];
  return (
    <Section title="Expectations">
      {expect.length === 0 && mustNot.length === 0 && <EmptyState>No expectations.</EmptyState>}
      <ul className="text-sm">
        {expect.map(([name, value]) => (
          <li key={name}>
            <span className="font-mono">{name}</span>: {JSON.stringify(value)}
          </li>
        ))}
        {mustNot.map((text) => (
          <li key={text}>
            <span className="font-mono">must_not</span>: {text}
          </li>
        ))}
      </ul>
      {trials.map((t) => (
        <div key={t.trial_index} className="rounded-md border border-border p-2 text-sm">
          <p className="font-medium">
            Trial {trialLabel(t.trial_index)}{" "}
            <span className="font-normal text-muted-foreground">{t.status}</span>
          </p>
          <ul>
            {t.expectations.map((e) => (
              <li key={e.name}>
                <span className="font-mono">{e.name}</span> {e.result}: expected {e.expected},
                observed {e.observed}
              </li>
            ))}
          </ul>
        </div>
      ))}
    </Section>
  );
}

function History({ detail, batch }: { detail: CaseView; batch: string }) {
  // Already newest batch first; a reused trial keeps its origin's recorded_at, so re-sorting misplaces reuse batches.
  const entries = detail.history;
  return (
    <Section title="History">
      {entries.length === 0 && <EmptyState>No history across batches.</EmptyState>}
      <ul className="flex flex-col gap-1 text-sm">
        {entries.map((h) => {
          const share = h.counted > 0 ? (h.passed / h.counted) * 100 : 0;
          return (
            <li
              key={h.batch}
              aria-current={h.batch === batch ? "true" : undefined}
              className={`flex items-center gap-2 rounded px-1 ${h.batch === batch ? "bg-muted font-medium" : ""}`}
            >
              <Link to={batchHref(h.batch)} className="w-24 truncate underline underline-offset-2">
                {h.batch}
              </Link>
              <span className="h-2 w-20 overflow-hidden rounded bg-muted-foreground/20" aria-hidden>
                <span className="block h-full bg-primary" style={{ width: `${share}%` }} />
              </span>
              <span>
                {h.passed}/{h.counted}
              </span>
              <span className="whitespace-nowrap text-xs text-muted-foreground">
                {formatTimestamp(h.recorded_at)}
              </span>
            </li>
          );
        })}
      </ul>
    </Section>
  );
}

function Branch({ node }: { node: BranchView }) {
  return (
    <li>
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <span className="font-medium">{node.point}</span>
        <span className="text-muted-foreground">{node.answer}</span>
        <Badge variant="outline">{node.state}</Badge>
        {node.passed != null && <span>{node.passed ? "passed" : "failed"}</span>}
        {(node.reason ?? node.error) && (
          <span className="text-xs text-muted-foreground">{node.reason ?? node.error}</span>
        )}
        {node.session_id && (
          <Link
            to={sessionHref(node.session_id)}
            aria-label="Open session"
            className="underline underline-offset-2"
          >
            session
          </Link>
        )}
      </div>
      {node.children && node.children.length > 0 && (
        <ul className="ml-4 border-l border-border pl-2">
          {node.children.map((c, i) => (
            <Branch key={i} node={c} />
          ))}
        </ul>
      )}
    </li>
  );
}

function Tree({ detail, batch }: { detail: CaseView; batch: string }) {
  const tree = detail.tree;
  return (
    <Section title="Branch tree">
      {(!tree || tree.trees.length === 0) && <EmptyState>No branch tree.</EmptyState>}
      {tree && tree.trees.length > 0 && (
        <>
          {tree.batch !== batch && (
            <p className="text-xs text-muted-foreground">
              This tree comes from batch{" "}
              <Link to={batchHref(tree.batch)} className="underline underline-offset-2">
                {tree.batch}
              </Link>
              .
            </p>
          )}
          {tree.trees.map((t) => (
            <div key={t.trial_index}>
              <p className="text-xs text-muted-foreground">Trial {trialLabel(t.trial_index)}</p>
              <ul>
                <Branch node={t.tree} />
              </ul>
            </div>
          ))}
        </>
      )}
    </Section>
  );
}

function Panel({ batch, caseKey }: { batch: string; caseKey: string }) {
  const { search } = useLocation();
  // A branched leaf is `key+path`, and the case route knows only the persona key.
  const detail = useCase(caseKey.split("+")[0]);
  const trials = useBatchTrials(batch);
  let body: ReactNode;
  if (detail.error instanceof ApiError && detail.error.status === 404)
    body = (
      <div className="p-4">
        <EmptyState>Case not found.</EmptyState>
      </div>
    );
  else if (detail.isPending) body = <LoadingState />;
  else if (detail.error) body = <ErrorState error={detail.error} refetch={detail.refetch} />;
  else {
    const d = detail.data;
    const mine = (trials.data ?? []).filter((t) => t.case_name === caseKey);
    body = (
      <div className="flex flex-col gap-4 p-4">
        <header className="flex flex-col gap-1">
          <h2 className="text-base font-medium">{d.name ?? d.key}</h2>
          <p className="flex gap-2 text-xs text-muted-foreground">
            {d.kind && <span>{d.kind}</span>}
            {d.tier && <Term term="tier">{d.tier}</Term>}
          </p>
          {d.opener && <p className="text-sm">{d.opener}</p>}
        </header>
        <Expectations detail={d} trials={mine} />
        <History detail={d} batch={batch} />
        <Tree detail={d} batch={batch} />
      </div>
    );
  }
  return (
    <aside
      aria-label="Case"
      className="w-full shrink-0 overflow-auto border-border md:w-96 md:border-l"
    >
      <div className="flex justify-end px-2 pt-2">
        <Link
          to={{ pathname: batchHref(batch), search }}
          aria-label="Close case panel"
          className="text-sm underline underline-offset-2"
        >
          Close
        </Link>
      </div>
      {body}
    </aside>
  );
}

export function CasePanel() {
  const batch = useSegmentParam("batch");
  const caseKey = useSegmentParam("caseKey");
  if (batch === null || caseKey === null) {
    return (
      <aside className="w-full shrink-0 border-border p-4 md:w-96 md:border-l">
        <EmptyState>Case not found.</EmptyState>
      </aside>
    );
  }
  return <Panel batch={batch} caseKey={caseKey} />;
}
