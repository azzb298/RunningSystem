export type PublishRequest = {
  rules: Record<string, unknown>;
  scope?: Record<string, unknown>;
  expected_version: number;
  request_key: string;
};

// Keep a request identity across uncertain network outcomes. Editing its input
// creates a new identity; refreshing the editor explicitly starts a new attempt.
export function createPublishAttempt(newKey: () => string = () => crypto.randomUUID()) {
  let pending: { signature: string; request: PublishRequest } | undefined;
  return {
    request(planId: string, expectedVersion: number, rules: Record<string, unknown>, scope?: Record<string, unknown>) {
      const signature = JSON.stringify([planId, expectedVersion, rules, scope]);
      if (!pending || pending.signature !== signature) {
        pending = { signature, request: {
          rules: JSON.parse(JSON.stringify(rules)),
          ...(scope ? { scope: JSON.parse(JSON.stringify(scope)) } : {}),
          expected_version: expectedVersion,
          request_key: newKey(),
        } };
      }
      return structuredClone(pending.request);
    },
    reset() { pending = undefined; },
  };
}
