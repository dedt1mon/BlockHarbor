"use strict";

// Completion already goes to the bell once in tick(). Keep actual failures
// in that same notification. The build error log holds the complete history.
window.BatchUI = Object.freeze({
  message(job) {
    if (job?.kind !== "catalog-install" || job.busy || job.cancelled || !Array.isArray(job.items)) return;
    const lines = [job.message];
    for (const item of job.items.slice(0, 32)) {
      if (!["incompatible", "error"].includes(item?.status) || !item.error || item.error === job.message) continue;
      const title = item.title || item.project;
      lines.push(title ? title + " — " + item.error : item.error);
    }
    return lines.filter(Boolean).join("\n");
  },
});
