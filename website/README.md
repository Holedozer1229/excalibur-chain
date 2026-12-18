# Aetherion EXCAL website

This is the static public-facing site for the EXCAL chain. It is intentionally
separate from the technical documentation under `docs/`.

## Preview locally

From the repository root:

```powershell
python -m http.server 8000 --directory website
```

Open `http://localhost:8000`.

## Publish

`.github/workflows/deploy-website.yml` publishes the `website/` directory to
GitHub Pages on pushes to `master` and on manual workflow dispatch. Set the
repository's Pages build source to **GitHub Actions**. A custom domain requires
the corresponding Pages and DNS configuration; this repository does not change
DNS records.

The page links to the repository's `master` branch and latest release so source,
documentation, and downloads remain the authoritative project records.
