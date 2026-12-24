import type { Command } from 'commander';
import type { SearchResult } from '@web-tools/toolkit';
import { runTool } from '../run.js';

export function registerSearchCommand(program: Command) {
  program
    .command('search')
    .description('Search the web via SearXNG')
    .argument('<query>', 'Search query')
    .option('-l, --limit <n>', 'Max results (default: 10)', '10')
    .option('-e, --engines <list>', 'Comma-separated engines (e.g. "google,brave")')
    .action(async (query: string, opts: { limit: string; engines?: string }) => {
      const results = (
        await runTool('web_search', {
          query,
          limit: parseInt(opts.limit, 10),
          ...(opts.engines ? { engines: opts.engines } : {}),
        })
      ).data as SearchResult[];

      if (program.opts().json) {
        console.log(JSON.stringify(results, null, 2));
        return;
      }

      if (results.length === 0) {
        console.log('No results found.');
        return;
      }

      for (const [i, r] of results.entries()) {
        console.log(`${i + 1}. ${r.title}`);
        console.log(`   ${r.url}`);
        if (r.description) console.log(`   ${r.description}`);
        console.log();
      }
    });
}

export function registerCompanySiteCommand(program: Command) {
  program
    .command('company-site')
    .description("Find a company's own website, proved by the VAT number it prints")
    .argument('<name>', "The company's name")
    .option('--vat <vat>', 'Its VAT number (without it there is no match, only candidates)')
    .option('--city <city>', 'Its town')
    .option('--by <searches>', 'Searches to run: vat, name (default: both, vat first)')
    .option('-l, --limit <n>', 'Candidate sites to read (default: 5)')
    .action(async (name: string, opts: { vat?: string; city?: string; by?: string; limit?: string }) => {
      const r = (
        await runTool('web_company_site', {
          name,
          ...(opts.vat ? { vat: opts.vat } : {}),
          ...(opts.city ? { city: opts.city } : {}),
          ...(opts.by ? { by: opts.by.split(',') } : {}),
          ...(opts.limit ? { limit: parseInt(opts.limit, 10) } : {}),
        })
      ).data as {
        match: { domain: string; url: string; vatNumber: { value: string }; emails: string[]; phoneNumbers: string[] } | null;
        candidates: { domain: string; status: string; matches: boolean; vatNumbers?: { value: string }[] }[];
        took_ms: number;
      };
      if (program.opts().json) {
        console.log(JSON.stringify(r, null, 2));
        return;
      }
      if (r.match) {
        console.log(`${r.match.domain}  (${r.match.vatNumber.value} on ${r.match.url})`);
        if (r.match.emails.length) console.log(`   emails: ${r.match.emails.join(', ')}`);
        if (r.match.phoneNumbers.length) console.log(`   phones: ${r.match.phoneNumbers.join(', ')}`);
      } else {
        console.log('No site prints that VAT number.');
      }
      for (const c of r.candidates) {
        console.log(`   ${c.matches ? '✓' : '·'} ${c.domain} [${c.status}] ${(c.vatNumbers ?? []).map((v) => v.value).join(' ')}`);
      }
      console.log(`   ${r.took_ms} ms`);
    });
}
