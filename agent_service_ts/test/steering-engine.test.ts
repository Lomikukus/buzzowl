// The steering message must actually reach a running agent — checked against the
// real Pi engine with its built-in test model (no network, no tokens).
import assert from 'node:assert/strict';
import { test } from 'node:test';

import { Agent } from '@earendil-works/pi-agent-core';
import { fauxAssistantMessage, fauxText, fauxToolCall, registerFauxProvider } from '@earendil-works/pi-ai';
import { Type } from '@sinclair/typebox';

import { newSteeringState, nextSteering } from '../src/steering.ts';

test('after the threshold the running agent receives the narrow-down message', async () => {
  const faux = registerFauxProvider();
  const toolCallLog: Array<{ tool: string }> = [];
  const seenByModel: string[] = [];

  // The "model": keeps calling the tool until it has been told to narrow down, then writes up.
  const step = (context: { messages: Array<{ role: string; content: unknown }> }) => {
    const text = JSON.stringify(context.messages);
    seenByModel.push(text);
    if (text.includes('Stop following every breadcrumb')) return fauxAssistantMessage(fauxText('Final report.'));
    if (toolCallLog.length >= 12) return fauxAssistantMessage(fauxText('Gave up without being steered.'));
    return fauxAssistantMessage(fauxToolCall('look', { q: `angle ${toolCallLog.length}` }), { stopReason: 'toolUse' });
  };
  faux.setResponses(Array.from({ length: 20 }, () => step as never));

  const look = {
    name: 'look', label: 'Look', description: 'look something up',
    parameters: Type.Object({ q: Type.String() }),
    execute: async () => { toolCallLog.push({ tool: 'look' }); return { content: [{ type: 'text', text: 'nothing new' }], details: {} }; },
  };
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const agent = new (Agent as any)({
    initialState: { systemPrompt: 'test', model: faux.getModel(), tools: [look], messages: [] },
    getApiKey: () => 'test',
  });

  // the same wiring as runPiAgent
  const cfg = { afterToolCalls: 3, repeatEvery: 100, maxRunTimeMs: 60 * 60_000, wrapUpAtFraction: 0.85 };
  const state = newSteeringState();
  const started = Date.now();
  agent.subscribe(() => {
    const text = nextSteering(cfg, state, {
      toolCalls: toolCallLog.length, elapsedMs: Date.now() - started, agentType: 'osint', subject: 'Bmw',
    });
    if (text) agent.steer({ role: 'user', content: [{ type: 'text', text }], timestamp: Date.now() });
  });

  try {
    await agent.prompt('Find the newest news about Bmw.');
  } finally {
    faux.unregister();
  }

  assert.equal(state.nudges, 1, 'the nudge is sent once');
  assert.ok(seenByModel.some(t => t.includes('NEWEST news about Bmw')), 'the model saw the steering text');
  assert.ok(toolCallLog.length >= 3 && toolCallLog.length <= 5, `stopped soon after the nudge (made ${toolCallLog.length} calls)`);
  const last = agent.state.messages[agent.state.messages.length - 1];
  assert.match(JSON.stringify(last), /Final report/);
});
