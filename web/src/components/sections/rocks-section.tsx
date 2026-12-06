"use client";
import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { Input } from "@/components/ui/input";
import { Progress } from "@/components/ui/progress";
import { Skeleton } from "@/components/ui/skeleton";
import type { Rock } from "@/lib/api/types";
import { keys } from "@/lib/keys";
import { call, useApiMutation, useRocks } from "@/lib/queries";
import { formatDay } from "@/lib/time";
import { cn } from "@/lib/utils";

const STATUS: Record<Rock["status"], { label: string; cls: string }> = {
  on_track: { label: "On track", cls: "border-success text-success" },
  off_track: { label: "Off track", cls: "border-destructive text-destructive" },
  complete: { label: "Complete", cls: "border-primary" },
};

/** Rocks come from the seed; Milestones are editable (their Rock's status follows); an off-track Rock can be made an Issue. */
export function RocksSection({ teamId, canWrite }: { teamId: string; canWrite: boolean }) {
  const q = useRocks(teamId);
  return (
    <Card>
      <CardHeader>
        <CardTitle>Rocks</CardTitle>
        <CardDescription>This quarter{q.data?.[0] ? ` (${q.data[0].quarter})` : ""}. Expand a Rock for its Milestones.</CardDescription>
      </CardHeader>
      <CardContent className="grid gap-2">
        {q.isLoading && <Skeleton className="h-24" />}
        {q.data?.length === 0 && <p className="text-sm text-muted-foreground">No Rocks this quarter.</p>}
        {q.data?.map((r) => (
          <Collapsible key={r.id} className="rounded-lg border" data-testid={`rock-${r.id}`}>
           {/* The trigger covers the summary only; "Make it an Issue" is a sibling button, never nested in it. */}
           <div className="flex items-center gap-2 pr-3">
            <CollapsibleTrigger className="flex min-w-0 flex-1 flex-wrap items-center gap-3 p-3 text-left">
              <div className="min-w-0 flex-1">
                <div className="font-medium">{r.title}</div>
                <div className="text-xs text-muted-foreground">{r.owner.name} · {r.milestones.length} Milestones</div>
              </div>
              <div className="flex w-36 items-center gap-2">
                <Progress value={r.progress_percent} aria-label={`${r.progress_percent}% complete`} />
                <span className="w-9 text-right text-xs tabular-nums">{r.progress_percent}%</span>
              </div>
              <Badge variant="outline" className={STATUS[r.status].cls}>{STATUS[r.status].label}</Badge>
            </CollapsibleTrigger>
            {r.status === "off_track" && <RockIssue teamId={teamId} rock={r} canWrite={canWrite} />}
           </div>
            <CollapsibleContent>
              <ul className="border-t px-3 py-2 text-sm">
                {r.milestones.length === 0 && <li className="text-muted-foreground">No Milestones.</li>}
                {r.milestones.map((m) => <MilestoneRow key={m.id} teamId={teamId} m={m} canWrite={canWrite} />)}
              </ul>
            </CollapsibleContent>
          </Collapsible>
        ))}
      </CardContent>
    </Card>
  );
}

function RockIssue({ teamId, rock, canWrite }: { teamId: string; rock: Rock; canWrite: boolean }) {
  const raise = useApiMutation(teamId, ["issues", "rocks"], () => call.issueFromRock(rock.id),
    { success: `“Rock off track: ${rock.title}” is on the Issues list` });
  if (rock.open_issue_id) return <Badge variant="outline">Issue</Badge>;
  if (!canWrite) return null;
  return (
    <Button size="sm" variant="ghost" className="h-6 px-2 text-xs text-destructive" data-testid={`issue-from-${rock.id}`}
            disabled={raise.isPending} onClick={() => { if (!raise.isPending) raise.mutate(undefined); }}>
      Make it an Issue
    </Button>
  );
}

type Milestone = Rock["milestones"][number];

function MilestoneRow({ teamId, m, canWrite }: { teamId: string; m: Milestone; canWrite: boolean }) {
  const qc = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [title, setTitle] = useState(m.title);
  const [due, setDue] = useState(m.due_date);
  const edit = useApiMutation(teamId, ["rocks"], (change: { done?: boolean; title?: string; due_date?: string }) =>
    call.editMilestone(m.id, change, m.version), {
    onData: () => setEditing(false),
    quiet: (e) => {
      if (e.code !== "stale_write") return false;
      toast.warning(`Someone changed “${m.title}” a moment ago. Your change wasn't saved.`);
      qc.invalidateQueries({ queryKey: keys.topic(teamId, "rocks") });
      setEditing(false);
      return true;
    },
  });

  if (editing) {
    return (
      <li className="py-1">
        <form className="flex flex-wrap items-center gap-2" onSubmit={(ev) => {
          ev.preventDefault();
          const change: { title?: string; due_date?: string } = {};
          if (title.trim() !== m.title) change.title = title.trim();
          if (due !== m.due_date) change.due_date = due;
          if (Object.keys(change).length === 0) return setEditing(false);
          edit.mutate(change);
        }}>
          <Input aria-label="Milestone title" className="h-7 flex-1" value={title} maxLength={200} required autoFocus
                 onChange={(ev) => setTitle(ev.target.value)} />
          <Input aria-label="Due date" type="date" className="h-7 w-36" value={due} required
                 onChange={(ev) => setDue(ev.target.value)} />
          <Button size="sm" className="h-7" type="submit" disabled={edit.isPending}>Save</Button>
          <Button size="sm" className="h-7" variant="ghost" type="button" onClick={() => setEditing(false)}>Cancel</Button>
        </form>
      </li>
    );
  }
  return (
    <li className={cn("flex items-center gap-2 py-0.5", m.done && "text-muted-foreground")} data-testid={`milestone-${m.id}`}>
      {canWrite ? (
        <input type="checkbox" className="size-4 accent-primary" checked={m.done} disabled={edit.isPending}
               aria-label={`${m.title}: ${m.done ? "done" : "not done"}`}
               onChange={(ev) => { if (!edit.isPending) edit.mutate({ done: ev.target.checked }); }} />
      ) : (
        <span aria-hidden>{m.done ? "☑" : "☐"}</span>
      )}
      <span className={cn("flex-1", m.done && "line-through")}>{m.title}</span>
      <span className="text-xs">due {formatDay(m.due_date)}</span>
      {m.past_due && <Badge variant="destructive">Past due</Badge>}
      {!canWrite && <span className="sr-only">{m.done ? "done" : "not done"}</span>}
      {canWrite && (
        <Button size="sm" variant="ghost" className="h-6 px-2 text-xs" aria-label={`Edit ${m.title}`}
                onClick={() => { setTitle(m.title); setDue(m.due_date); setEditing(true); }}>
          Edit
        </Button>
      )}
    </li>
  );
}
