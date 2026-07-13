import boto3
import pandas as pd
from datetime import datetime

PROFILES_FILE = "profiles.txt"
OUTPUT_SHEET_NAME = "HostedZone_Summary"


def get_hosted_zone_count(route53_client):
    """
    Returns total number of hosted zones in the account (handles pagination)
    """
    count = 0
    marker = None

    while True:
        if marker:
            response = route53_client.list_hosted_zones(Marker=marker)
        else:
            response = route53_client.list_hosted_zones()

        count += len(response.get("HostedZones", []))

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

            # Get account ID
            sts = session.client("sts")
            account_id = sts.get_caller_identity()["Account"]

            # Route53 is global
            route53 = session.client("route53")

            # Get hosted zone count
            hosted_zone_count = get_hosted_zone_count(route53)

            results.append({
                "AWS Account ID": account_id,
                "AWS Account Name": profile,
                "Number of Hosted Zones": hosted_zone_count,
            })

        except Exception as e:
            print(f"  ⚠️ Error in profile '{profile}': {e}")
            continue

    # ---------- Create DataFrame ----------
    df = pd.DataFrame(results)

    # ---------- Save to Excel ----------
    outfile = f"Route53_HostedZones_{datetime.now():%Y%m%d_%H%M}.xlsx"
    with pd.ExcelWriter(outfile, engine="openpyxl") as writer:
        df.to_excel(writer, sheet_name=OUTPUT_SHEET_NAME, index=False)

    print(f"\n✅ Report saved: {outfile}")


if __name__ == "__main__":
    main()