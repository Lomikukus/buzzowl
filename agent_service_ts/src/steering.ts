/**
 * steering.ts — mid-run course corrections for long agent runs.
 *
 * A run is not cut off for being thorough: the only hard stop is the wall
 * clock (config.maxRunTimeMs). But a model that keeps following every
 * breadcrumb spends a user's allowance on detail nobody reads. What a seller
 * needs for a client is a general summary and the newest news — so once a run
 * has made many tool calls it is told to narrow down to exactly that, and
 * shortly before the time limit it is told to write up.
 *
 * Pure decision logic here; runPiAgent delivers the text with agent.steer().
 */

export interface SteeringConfig {
  /** First nudge after this many tool calls (0 = never). */
  afterToolCalls: number;
  /** Repeat the nudge every this many further tool calls (0 = once only). */
  repeatEvery: number;
  /** Hard runtime limit of a run, in ms. */
  maxRunTimeMs: number;
  /** Tell the agent to write up when this fraction of the runtime is used. */
  wrapUpAtFraction: number;
}

export interface SteeringState {
  nudges: number;       // tool-call nudges sent so far
  wrapUpSent: boolean;  // the time-limit message goes out once
}

export const newSteeringState = (): SteeringState => ({ nudges: 0, wrapUpSent: false });

/** Agent types that research a client — for them "what matters" is summary + newest news. */
const CLIENT_AGENTS = new Set(['research', 'osint', 'pain_point_research', 'enrichment', 'news_scan']);

export function focusText(agentType: string, subject: string, toolCalls: number, repeat: boolean): string {
  const lead = repeat
    ? `You have now made ${toolCalls} tool calls and were already asked to narrow down.`
    : `You have made ${toolCalls} tool calls on this task.`;
  if (CLIENT_AGENTS.has(agentType)) {
    return `${lead} Stop following every breadcrumb. From here on:\n` +
      `1. Do not open new lines of inquiry and do not re-verify what you already have.\n` +
      `2. Search only for the NEWEST news about ${subject} — the last few weeks and months — and only where you have not covered it yet.\n` +
      `3. Then write the final document: a general summary of ${subject} followed by the newest news, each item dated and sourced.\n` +
      (repeat ? 'Write the final document now.' : 'Aim to finish within the next few tool calls.');
  }
  return `${lead} Stop following every breadcrumb. Do not open new lines of inquiry or re-verify what you already have. ` +
    `Cover only what is still missing and most important for the task, then write the final document. ` +
    (repeat ? 'Write it now.' : 'Aim to finish within the next few tool calls.');
}

export function wrapUpText(minutesLeft: number): string {
  return `Time is almost up: this run is stopped in about ${Math.max(1, Math.round(minutesLeft))} minutes. ` +
    'Do not search or fetch anything else. Write the final document now with what you have.';
}

/**
 * Which message (if any) the agent should get now. Mutates `state` so each
 * message goes out once. Call after every tool result.
 */
export function nextSteering(
  cfg: SteeringConfig, state: SteeringState,
  now: { toolCalls: number; elapsedMs: number; agentType: string; subject: string },
): string | null {
  if (!state.wrapUpSent && cfg.maxRunTimeMs > 0 && now.elapsedMs >= cfg.maxRunTimeMs * cfg.wrapUpAtFraction) {
    state.wrapUpSent = true;
    return wrapUpText((cfg.maxRunTimeMs - now.elapsedMs) / 60_000);
  }
  if (cfg.afterToolCalls > 0 && !state.wrapUpSent) {
    const due = cfg.afterToolCalls + state.nudges * cfg.repeatEvery;
    const more = state.nudges === 0 || cfg.repeatEvery > 0;
    if (more && now.toolCalls >= due) {
      const repeat = state.nudges > 0;
      state.nudges++;
      return focusText(now.agentType, now.subject, now.toolCalls, repeat);
    }
  }
  return null;
}
