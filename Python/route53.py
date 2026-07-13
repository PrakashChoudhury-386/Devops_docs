import boto3
import pandas as pd
from datetime import datetime

PROFILES_FILE = "profiles.txt"
OUTPUT_SHEET_NAME = "Route53_Summary"


def get_all_hosted_zones(route53_client):
    zones = []
    marker = None

    while True:
        if marker:
            response = route53_client.list_hosted_zones(Marker=marker)
        else:
            response = route53_client.list_hosted_zones()

        for zone in response.get("HostedZones", []):
            zones.append(zone.get("Name", "").rstrip("."))

        if response.get("IsTruncated"):
            marker = response.get("NextMarker")
        else:
            break

    return zones


def get_health_check_count(route53_client):
    count = 0
    marker = None

    while True:
        if marker:
            response = route53_client.list_health_checks(Marker=marker)
        else:
            response = route53_client.list_health_checks()

        count += len(response.get("HealthChecks", []))

        if response.get("IsTruncated"):
            marker = response.get("NextMarker")
        else:
            break

    return count


def main():
    # ---------- Read profiles ----------
    try:
        with open(PROFILES_FILE) as f:
            profiles = [l.strip() for l in f if l.strip()]
    except FileNotFoundError:
        print("profiles.txt not found.")
        return

    print(f"\nTotal profiles found: {len(profiles)}\n")

    results = []

    # ---------- Loop profiles ----------
    for idx, profile in enumerate(profiles, 1):
        print(f"Processing profile: {profile} ({idx}/{len(profiles)})")

        try:
            session = boto3.Session(profile_name=profile)

            # Account ID
            sts = session.client("sts")
            account_id = sts.get_caller_identity()["Account"]

            # Route53 (global)
            route53 = session.client("route53")

            # Counts
            hosted_zones = get_all_hosted_zones(route53)
            hosted_zone_count = len(hosted_zones)
            health_check_count = get_health_check_count(route53)

            if hosted_zones:
                for zone_name in hosted_zones:
                    results.append({
                        "AWS Account ID": account_id,
                        "AWS Account Name": profile,
                        "Zone Name": zone_name,
                        "Number of Hosted Zones": hosted_zone_count,
                        "Number of Health Checks": health_check_count,
                    })
            else:
                results.append({
                    "AWS Account ID": account_id,
                    "AWS Account Name": profile,
                    "Zone Name": "",
                    "Number of Hosted Zones": 0,
                    "Number of Health Checks": health_check_count,
                })

        except Exception as e:
            print(f"  ⚠️ Error in profile '{profile}': {e}")
            continue

    # ---------- DataFrame ----------
    df = pd.DataFrame(results, columns=[
        "AWS Account ID",
        "AWS Account Name",
        "Zone Name",
        "Number of Hosted Zones",
        "Number of Health Checks",
    ])

    # ---------- Save ----------
    outfile = f"Route53_Summary_{datetime.now():%Y%m%d_%H%M}.xlsx"
    with pd.ExcelWriter(outfile, engine="openpyxl") as writer:
        df.to_excel(writer, sheet_name=OUTPUT_SHEET_NAME, index=False)

    print(f"\n✅ Report saved: {outfile}")


if __name__ == "__main__":
    main()