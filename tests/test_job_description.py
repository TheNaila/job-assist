from datetime import datetime, timezone
import unittest

from job_assist_agent.job_description import (
    JobDescription,
    build_job_description,
    html_to_text,
    make_filename,
    sanitize_filename,
)


class JobDescriptionTests(unittest.TestCase):
    def test_html_to_text_extracts_visible_content_and_title(self) -> None:
        html = """
        <html>
          <head>
            <title>Senior Engineer | Example Co</title>
            <style>.hidden { display: none; }</style>
          </head>
          <body>
            <script>window.secret = "ignore me";</script>
            <main>
              <h1>Senior Engineer</h1>
              <p>Build helpful products.</p>
              <ul><li>Python</li><li>Cloud services</li></ul>
            </main>
          </body>
        </html>
        """

        text, title = html_to_text(html)

        self.assertEqual(title, "Senior Engineer | Example Co")
        self.assertIn("Senior Engineer", text)
        self.assertIn("Build helpful products.", text)
        self.assertIn("Python", text)
        self.assertNotIn("ignore me", text)
        self.assertNotIn("display: none", text)

    def test_build_job_description_combines_downloaded_and_pasted_text(self) -> None:
        description = build_job_description(
            url="https://example.com/jobs/backend-engineer",
            pasted_text="My note: remote-friendly role.",
            downloaded_html="<title>Backend Engineer - Example</title><p>Own APIs.</p>",
        )

        self.assertEqual(description.title, "Backend Engineer")
        self.assertEqual(description.source_url, "https://example.com/jobs/backend-engineer")
        self.assertIn("Own APIs.", description.body)
        self.assertIn("remote-friendly", description.body)

    def test_sanitize_filename_removes_onedrive_reserved_characters(self) -> None:
        self.assertEqual(
            sanitize_filename('Senior: Engineer / Platform? * "Remote"'),
            "Senior Engineer Platform Remote",
        )

    def test_make_filename_uses_timestamp_and_markdown_extension(self) -> None:
        description = JobDescription(
            title="Backend Engineer",
            source_url="https://example.com/jobs/backend",
            body="Build APIs.",
            captured_at=datetime(2026, 5, 27, 22, 39, 0, tzinfo=timezone.utc),
        )

        self.assertEqual(
            make_filename(description),
            "20260527-223900 - example.com backend - Backend Engineer.md",
        )


if __name__ == "__main__":
    unittest.main()
