from datetime import datetime

with open("reports/status.md", "w") as f:
    f.write("# HomeLab Health Checker\n\n")
    f.write(f"Updated: {datetime.now()}\n")
