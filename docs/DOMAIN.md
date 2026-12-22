# exaltengine.com

The public site (the viewer plus About, How to set up, Privacy and Terms) is published by
`.github/workflows/pages.yml` and served at **exaltengine.com**, with **www.exaltengine.com**
redirecting to it. It went live on 22 December 2026, with HTTPS enforced; the steps below are how it
was set up.

The plugin's `homepage`, `privacyPolicyUrl` and `termsOfServiceUrl` already point at
`https://exaltengine.com`, and every page's footer ends with a link to it.

## No CNAME file

The site is published by our own GitHub Actions workflow, and for that GitHub says: "no `CNAME` file
is created, and any existing `CNAME` file is ignored and is not required." The custom domain is set in
the repository's **Settings** > **Pages** instead. Every link on the site is relative, so it works both
at `kovza.github.io/exalt-engine` and at the root of `exaltengine.com`.

## DNS records to enter at the registrar

Delete any records the registrar added by itself for the bare domain and for `www` (a parking page,
say) first: GitHub says extra `A`, `AAAA`, `ALIAS` or `ANAME` records on `@`, or other records for
`www`, can stop the HTTPS certificate.

| Type | Name (host) | Value |
|---|---|---|
| `A` | `@` | `185.199.108.153` |
| `A` | `@` | `185.199.109.153` |
| `A` | `@` | `185.199.110.153` |
| `A` | `@` | `185.199.111.153` |
| `AAAA` | `@` | `2606:50c0:8000::153` |
| `AAAA` | `@` | `2606:50c0:8001::153` |
| `AAAA` | `@` | `2606:50c0:8002::153` |
| `AAAA` | `@` | `2606:50c0:8003::153` |
| `CNAME` | `www` | `kovza.github.io` |
| `TXT` | `_github-pages-challenge-kovza` | the code GitHub shows when you verify the domain (below) |

- The `www` record points at `kovza.github.io` only, without the repository's name, and not at the
  `*.pages.github.io` address the Pages settings may show.
- The `AAAA` records are for IPv6; GitHub recommends having the `A` records too.
- **No wildcard records** (`*.exaltengine.com`): GitHub says they put the domain at risk of takeover
  even after it's verified.
- **If the registrar can't put records on the bare domain** (`@`): if it offers an `ALIAS` or `ANAME`
  record, use one with the value `kovza.github.io` in place of all eight `A` and `AAAA` records. If it
  offers neither, move the domain's DNS to a provider that does (any common DNS host can hold `A`
  records on `@`); the records above stay the same. (A provider that proxies traffic, such as
  Cloudflare's orange cloud, must be set to DNS only for these records, or GitHub can't issue the
  certificate: from Cloudflare's own setup, not from GitHub's docs.)
- **If the registrar has `CAA` records** (most don't), one must allow `letsencrypt.org`, which issues
  GitHub's certificates. GitHub's docs don't mention this; it's how Let's Encrypt works.
- DNS changes can take up to 24 hours to reach everyone.

## Launch-day order

1. **Verify the domain first** (it stops anyone else's repository from using it): your profile picture
   > **Settings** (your profile's, not the repository's) > **Pages** > **Add a domain**, enter
   `exaltengine.com`. GitHub shows a `TXT` record: add it at the registrar as in the table, wait for it
   (immediate, or up to 24 hours), then **Continue verifying** > **Verify**. Keep the `TXT` record
   afterwards. This can be done any day before launch: it publishes nothing.
2. **Make the repository public**, then turn Pages on: the repository's **Settings** > **Pages** >
   **Source**: **GitHub Actions**. If **Actions** lists the "Deploy viewer to GitHub Pages" workflow as
   disabled, open it and click **Enable workflow** first. Run it (or push to `main`)
   and check the site at `https://kovza.github.io/exalt-engine/`.
3. **Add the custom domain:** **Settings** > **Pages** > **Custom domain**: `exaltengine.com`, **Save**.
   GitHub says to add it there before entering the DNS records.
4. **Enter the DNS records** above (the `A`, `AAAA` and `www` ones; the `TXT` one is in already).
5. **Enforce HTTPS:** once the domain shows a check mark, tick **Enforce HTTPS** in the same place. It
   can take up to 24 hours to become available. If the check hasn't finished several minutes after
   saving, GitHub says to remove the domain, enter it again and save.
6. **Check it:** `https://exaltengine.com/`, `https://exaltengine.com/privacy.html` and
   `https://exaltengine.com/terms.html` load; `https://www.exaltengine.com/` and
   `http://exaltengine.com/` both end up at `https://exaltengine.com/`.
7. **Turn the footer's address into a link** (`viewer/index.html`, `viewer/start.html` and the four
   `website/` pages; `tests/test_site.py` and `viewer/tests/pages.test.js` check it): done.

With `exaltengine.com` as the custom domain and both sets of records in place, GitHub redirects
`www.exaltengine.com` to `exaltengine.com` by itself.

## Checking the records

On a Mac or Linux:

```bash
dig exaltengine.com +noall +answer -t A
dig exaltengine.com +noall +answer -t AAAA
dig www.exaltengine.com +nostats +nocomments +nocmd
dig _github-pages-challenge-kovza.exaltengine.com +nostats +nocomments +nocmd TXT
```

The first two should list exactly the four addresses each from the table, the third a `CNAME` to
`kovza.github.io.`, the fourth GitHub's code. On Windows, `Resolve-DnsName exaltengine.com` does the
same.

*Sources: GitHub's [managing a custom domain](https://docs.github.com/en/pages/configuring-a-custom-domain-for-your-github-pages-site/managing-a-custom-domain-for-your-github-pages-site),
[about custom domains](https://docs.github.com/en/pages/configuring-a-custom-domain-for-your-github-pages-site/about-custom-domains-and-github-pages),
[verifying a domain](https://docs.github.com/en/pages/configuring-a-custom-domain-for-your-github-pages-site/verifying-your-custom-domain-for-github-pages)
and [HTTPS](https://docs.github.com/en/pages/getting-started-with-github-pages/securing-your-github-pages-site-with-https),
checked 21 December 2026.*
