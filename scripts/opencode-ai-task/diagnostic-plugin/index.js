// OpenCode V2 shell lifecycle hook. The runner supplies the trusted snapshot
// outside the target checkout; this is operational guidance, not isolation.
import { writeFileSync } from "node:fs";
import { join } from "node:path";

const quote = (value) => "'" + String(value).replaceAll("'", "'\\''") + "'";

export default {
  id: "central-ai-diagnostic-guard",
  async setup(ctx) {
    const state = process.env.AI_GUARD_STATE;
    const scripts = process.env.TRUSTED_SCRIPTS;
    if (!state || !scripts) throw new Error("Missing central diagnostic guard environment");
    await ctx.shell.hook("create.before", (event) => {
      const original = event.command;
      const longCheck = /^# ai-project-check: [^\n]+\n/.test(original);
      const cap = longCheck ? 305000 : 65000;
      const requested = Math.min(event.timeout || cap, cap);
      event.command = ["bash", join(scripts, "diagnostic-guard.sh"), event.shell,
        original, String(requested)].map(quote).join(" ");
      event.timeout = requested;
      // Preserve the runner guard environment for the actual child process.
      for (const name of ["AI_GUARD_STATE", "AI_GUARD_ATTEMPT_START", "BASE_SHA", "GITHUB_WORKSPACE"]) {
        event.env[name] = process.env[name];
      }
      // Optional graph queries need the run-local paths and opt-in flag.
      for (const name of ["CENTRAL_GRAPHIFY_ENABLED", "RUNNER_TEMP", "TRUSTED_SCRIPTS"]) {
        if (process.env[name] !== undefined) event.env[name] = process.env[name];
      }
    });
    writeFileSync(join(state, "loaded"), "shell hook registered\n");
  },
};
