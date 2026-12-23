// Run with: node --test src/components/DownloadFiling/jobsApi.test.js
import assert from "node:assert/strict";
import { test } from "node:test";
import { waitForJob } from "./jobsApi.js";

const noWait = async () => {};

test("returns the job once it has finished", async () => {
  const states = ["queued", "running", "succeeded"];
  let calls = 0;
  const job = await waitForJob("j1", {
    fetchJob: async (id) => ({ job_id: id, status: states[calls++], message: "ok" }),
    sleep: noWait,
  });
  assert.equal(calls, 3);
  assert.equal(job.status, "succeeded");
});

test("partial and failed jobs are returned, not thrown", async () => {
  for (const status of ["partial", "failed"]) {
    const job = await waitForJob("j", { fetchJob: async () => ({ status }), sleep: noWait });
    assert.equal(job.status, status);
  }
});

test("a brief network drop is tolerated", async () => {
  let calls = 0;
  const job = await waitForJob("j", {
    fetchJob: async () => {
      if (++calls <= 2) throw new Error("network");
      return { status: "succeeded" };
    },
    sleep: noWait,
  });
  assert.equal(job.status, "succeeded");
});

test("three failures in a row are passed on", async () => {
  await assert.rejects(
    waitForJob("j", { fetchJob: async () => { throw new Error("down"); }, sleep: noWait }),
    /down/,
  );
});

test("gives up after the time limit", async () => {
  await assert.rejects(
    waitForJob("j", { fetchJob: async () => ({ status: "running" }), sleep: noWait, timeoutMs: -1 }),
    /too long/,
  );
});

test("aborting stops the waiting", async () => {
  const controller = new AbortController();
  const promise = waitForJob("j", {
    fetchJob: async () => ({ status: "running" }),
    signal: controller.signal,
    intervalMs: 10_000,
  });
  setTimeout(() => controller.abort(), 20);
  await assert.rejects(promise, { name: "AbortError" });
});

test("a fatal error such as an expired sign-in is not retried", async () => {
  let calls = 0;
  const expired = new Error("expired");
  await assert.rejects(
    waitForJob("j", {
      fetchJob: async () => {
        calls += 1;
        throw expired;
      },
      isFatal: (error) => error === expired,
      sleep: noWait,
    }),
    /expired/,
  );
  assert.equal(calls, 1);
});
