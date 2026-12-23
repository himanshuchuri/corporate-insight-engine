const FINISHED = ["succeeded", "partial", "failed"];

const sleepFor = (ms, signal) =>
  new Promise((resolve, reject) => {
    if (signal?.aborted) return reject(new DOMException("Aborted", "AbortError"));
    const timer = setTimeout(resolve, ms);
    signal?.addEventListener(
      "abort",
      () => {
        clearTimeout(timer);
        reject(new DOMException("Aborted", "AbortError"));
      },
      { once: true },
    );
  });

/**
 * Asks for a download job's status until it finishes, and returns the finished
 * job ({ status: "succeeded" | "partial" | "failed", message, ... }).
 *
 * fetchJob(jobId) must return the job. A few failed requests in a row are
 * tolerated (a brief network drop), then the error is passed on. An error for
 * which isFatal(error) is true (such as an expired sign-in) is passed on at once.
 * Gives up with an error after timeoutMs, and rejects with an AbortError when the
 * signal aborts.
 */
export async function waitForJob(
  jobId,
  {
    fetchJob,
    signal,
    intervalMs = 2000,
    timeoutMs = 20 * 60 * 1000,
    sleep = sleepFor,
    isFatal = () => false,
  },
) {
  const deadline = Date.now() + timeoutMs;
  let failures = 0;
  for (;;) {
    try {
      const job = await fetchJob(jobId);
      failures = 0;
      if (FINISHED.includes(job.status)) return job;
    } catch (error) {
      if (error?.name === "AbortError" || isFatal(error) || ++failures >= 3) throw error;
    }
    if (Date.now() >= deadline) throw new Error("The download is taking too long.");
    await sleep(intervalMs, signal);
  }
}
