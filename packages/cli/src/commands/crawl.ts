import type { Command } from 'commander';
import { printResult, runTool } from '../run.js';

export function registerCrawlCommand(program: Command) {
  program
    .command('crawl')
    .description('Crawl one or more URLs and extract content')
    .argument('<urls...>', 'URLs to crawl')
    .option('--selector <css>', 'CSS selector to target specific elements')
    .option('--timeout <ms>', 'Per-URL page load timeout in milliseconds')
    .option('--formats <list>', 'Comma-separated: markdown,links,emails,phoneNumbers,vatNumbers')
    .action(async (urls: string[], opts: { selector?: string; timeout?: string; formats?: string }) => {
      const params: Record<string, unknown> = { urls };
      if (opts.formats) params.formats = opts.formats.split(',').map((f) => f.trim()).filter(Boolean);
      if (opts.selector) params.css_selector = opts.selector;
      if (opts.timeout) params.timeout_ms = parseInt(opts.timeout, 10);

      printResult(await runTool('web_crawl', params));
    });

  program
    .command('map')
    .description("List a site's URLs from its sitemaps and homepage links")
    .argument('<url>', 'Site URL or bare domain')
    .option('--search <words>', 'Order links by relevance to these words')
    .option('--sitemap <mode>', 'include (default), only, or skip')
    .option('--limit <n>', 'Max links returned')
    .action(async (url: string, opts: { search?: string; sitemap?: string; limit?: string }) => {
      const params: Record<string, unknown> = { url };
      if (opts.search) params.search = opts.search;
      if (opts.sitemap) params.sitemap = opts.sitemap;
      if (opts.limit) params.limit = parseInt(opts.limit, 10);
      printResult(await runTool('web_map', params));
    });
}
