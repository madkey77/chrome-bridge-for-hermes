// Messages the bridge sends that are not browser commands: grant, policy.block, policy.status and
// approval.ask. This is the whole surface through which the bridge can touch rules or grants: the
// only thing it can do to the rules is add a block entry, and with "approve in Chrome" on it cannot
// grant anything at all (only a click in the extension's own approval window can).
import { CommandError, ERR } from './protocol.js';
import { Policy, loadRules, updateRules } from './policy.js';
import { isUnattended } from './grants.js';
import { cleanHost, grantHostProblem } from './hosts.js';

const bad = (msg) => new CommandError(ERR.BAD_REQUEST, msg);

export function createControl({ area, grants, approvals = null }) {
  return async function onControl(msg) {
    if (msg.type === 'grant') {
      if (typeof msg.session !== 'string' || !msg.session) throw bad('session is required');
      if (msg.scope !== 'task' && msg.scope !== 'session') throw bad('scope must be task or session');
      if (!Array.isArray(msg.sites) || !msg.sites.length || !msg.sites.every((s) => typeof s === 'string' && s.trim())) {
        throw bad('sites must be a non-empty list of hosts');
      }
      for (const s of msg.sites) {
        const why = grantHostProblem(cleanHost(s));
        if (why) throw bad(`bad site ${JSON.stringify(s)}: ${why}`);
      }
      // A scheduled task has nobody to answer for it: it only ever gets "only this time".
      if (isUnattended(msg.session) && msg.scope !== 'task') throw bad('a scheduled task can only get scope task');
      const rules = await loadRules(area);
      if (rules.browserApproval) {
        throw new CommandError(ERR.BROWSER_APPROVAL_ON,
          '"approve in Chrome" is on: access is given only in the approval window the extension shows; use approval.ask');
      }
      if (isUnattended(msg.session) && !rules.allowUnattended) {
        throw new CommandError(ERR.DISABLED, 'scheduled tasks cannot be granted access: turn on "allow in scheduled tasks" in the extension');
      }
      const until = await grants.grant(msg.session, msg.sites, msg.scope);
      return { until };
    }
    if (msg.type === 'approval.ask') {
      if (!approvals) throw new CommandError(ERR.DISABLED, 'approval in Chrome is not available');
      return approvals.ask({ session: msg.session, sites: msg.sites, plan: msg.plan });
    }
    if (msg.type === 'policy.block') {
      const added = await updateRules(area, (rules) => {
        const policy = new Policy(rules);
        let a;
        try { a = policy.addBlock(msg.host); } catch (e) { throw bad(String(e.message)); }
        rules.sites = policy.rules.sites;
        return a;
      });
      return { added };
    }
    if (msg.type === 'policy.status') {
      const policy = new Policy(await loadRules(area));
      return { ...policy.status(), grants: await grants.active() };
    }
    throw bad(`unknown control message: ${msg.type}`);
  };
}
