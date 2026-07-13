import boto3
import pandas as pd
from datetime import datetime
from botocore.exceptions import ClientError

# ---------- Config ----------
REGIONS = ["us-east-2", "us-west-2"]
PROFILES_FILE = "profiles.txt"

OUTPUT_SHEET_NAME = "EC2_Inventory"
SUMMARY_SHEET_NAME = "EC2_Summary"
PREFIX_LIST_SHEET_NAME = "Managed_Prefix_Lists"


def get_name_tag(tags):
    """
    Extract Name tag from EC2 tags
    """
    if not tags:
        return ""

    for tag in tags:
        if tag.get("Key", "").lower() == "name":
            return tag.get("Value", "")

    return ""


def flatten_tags(tags):
    """
    Convert tags into key=value format
    """
    if not tags:
        return ""

    return ", ".join(
        [f"{t.get('Key')}={t.get('Value')}" for t in tags]
    )


def get_all_prefix_list_entries(ec2, prefix_list_id, version=None):
    """
    Get all entries from a managed prefix list
    Handles pagination and optional TargetVersion
    """
    entries = []
    next_token = None

    while True:
        request_args = {
            "PrefixListId": prefix_list_id
        }

        # Only pass TargetVersion if valid integer
        if isinstance(version, int):
            request_args["TargetVersion"] = version

        if next_token:
            request_args["NextToken"] = next_token

        response = ec2.get_managed_prefix_list_entries(
            **request_args
        )

        entries.extend(response.get("Entries", []))

        next_token = response.get("NextToken")

        if not next_token:
            break

    return entries


def main():
    # ---------- Read AWS Profiles ----------
    try:
        with open(PROFILES_FILE) as f:
            profiles = [line.strip() for line in f if line.strip()]
    except FileNotFoundError:
        print("profiles.txt not found.")
        return

    print(f"\nTotal profiles found: {len(profiles)}\n")

    ec2_inventory = []
    prefix_list_inventory = []
    errors = []

    # ---------- Loop through profiles ----------
    for idx, profile in enumerate(profiles, 1):
        print(f"Processing profile: {profile} ({idx}/{len(profiles)})")

        try:
            session = boto3.Session(profile_name=profile)
            sts = session.client("sts")
            account_id = sts.get_caller_identity()["Account"]

        except Exception as e:
            print(f"Skipping profile {profile}: {e}")
            errors.append({
                "Profile": profile,
                "Region": "",
                "Step": "Session Creation",
                "Error": str(e)
            })
            continue

        # ---------- Loop through regions ----------
        for region in REGIONS:
            print(f"  → Region: {region}")

            try:
                ec2 = session.client("ec2", region_name=region)

                # ==================================================
                # EC2 INVENTORY
                # ==================================================
                paginator = ec2.get_paginator("describe_instances")

                for page in paginator.paginate():
                    reservations = page.get("Reservations", [])

                    for reservation in reservations:
                        for instance in reservation.get("Instances", []):

                            security_groups = ", ".join([
                                sg.get("GroupName", "")
                                for sg in instance.get(
                                    "SecurityGroups",
                                    []
                                )
                            ])

                            ec2_inventory.append({
                                "Account ID": account_id,
                                "Account Name": profile,
                                "Region": region,
                                "Instance ID": instance.get(
                                    "InstanceId",
                                    "N/A"
                                ),
                                "Instance Name": get_name_tag(
                                    instance.get("Tags")
                                ),
                                "Instance Type": instance.get(
                                    "InstanceType",
                                    "N/A"
                                ),
                                "State": instance.get(
                                    "State",
                                    {}
                                ).get(
                                    "Name",
                                    "N/A"
                                ),
                                "Private IP": instance.get(
                                    "PrivateIpAddress",
                                    "N/A"
                                ),
                                "Public IP": instance.get(
                                    "PublicIpAddress",
                                    "N/A"
                                ),
                                "VPC ID": instance.get(
                                    "VpcId",
                                    "N/A"
                                ),
                                "Subnet ID": instance.get(
                                    "SubnetId",
                                    "N/A"
                                ),
                                "AMI ID": instance.get(
                                    "ImageId",
                                    "N/A"
                                ),
                                "Platform": instance.get(
                                    "Platform",
                                    "Linux/Unix"
                                ),
                                "Key Pair": instance.get(
                                    "KeyName",
                                    "N/A"
                                ),
                                "Availability Zone": instance.get(
                                    "Placement",
                                    {}
                                ).get(
                                    "AvailabilityZone",
                                    "N/A"
                                ),
                                "Launch Time": instance.get(
                                    "LaunchTime",
                                    None
                                ),
                                "Security Groups": security_groups
                            })

                # ==================================================
                # MANAGED PREFIX LISTS
                # ==================================================
                prefix_paginator = ec2.get_paginator(
                    "describe_managed_prefix_lists"
                )

                for page in prefix_paginator.paginate():
                    prefix_lists = page.get("PrefixLists", [])

                    for prefix_list in prefix_lists:
                        prefix_list_id = prefix_list.get(
                            "PrefixListId"
                        )

                        version = prefix_list.get("Version")

                        try:
                            entries = get_all_prefix_list_entries(
                                ec2=ec2,
                                prefix_list_id=prefix_list_id,
                                version=version
                            )

                        except ClientError as e:
                            errors.append({
                                "Profile": profile,
                                "Region": region,
                                "Step": f"get_prefix_entries:{prefix_list_id}",
                                "Error": str(e)
                            })
                            entries = []

                        # One row per entry
                        if entries:
                            for entry in entries:
                                prefix_list_inventory.append({
                                    "Account ID": account_id,
                                    "Account Name": profile,
                                    "Region": region,
                                    "Prefix List ID": prefix_list_id,
                                    "Prefix List Name": prefix_list.get(
                                        "PrefixListName",
                                        ""
                                    ),
                                    "Owner ID": prefix_list.get(
                                        "OwnerId",
                                        ""
                                    ),
                                    "Address Family": prefix_list.get(
                                        "AddressFamily",
                                        ""
                                    ),
                                    "State": prefix_list.get(
                                        "State",
                                        ""
                                    ),
                                    "Max Entries": prefix_list.get(
                                        "MaxEntries",
                                        ""
                                    ),
                                    "Version": version,
                                    "CIDR Entry": entry.get(
                                        "Cidr",
                                        ""
                                    ),
                                    "Description": entry.get(
                                        "Description",
                                        ""
                                    ),
                                    "Tags": flatten_tags(
                                        prefix_list.get("Tags")
                                    )
                                })
                        else:
                            prefix_list_inventory.append({
                                "Account ID": account_id,
                                "Account Name": profile,
                                "Region": region,
                                "Prefix List ID": prefix_list_id,
                                "Prefix List Name": prefix_list.get(
                                    "PrefixListName",
                                    ""
                                ),
                                "Owner ID": prefix_list.get(
                                    "OwnerId",
                                    ""
                                ),
                                "Address Family": prefix_list.get(
                                    "AddressFamily",
                                    ""
                                ),
                                "State": prefix_list.get(
                                    "State",
                                    ""
                                ),
                                "Max Entries": prefix_list.get(
                                    "MaxEntries",
                                    ""
                                ),
                                "Version": version,
                                "CIDR Entry": "",
                                "Description": "",
                                "Tags": flatten_tags(
                                    prefix_list.get("Tags")
                                )
                            })

            except ClientError as e:
                print(f"Error in {profile} / {region}: {e}")
                errors.append({
                    "Profile": profile,
                    "Region": region,
                    "Step": "Region Processing",
                    "Error": str(e)
                })

    print("\nCompleted fetching EC2 inventory and managed prefix lists.\n")

    # ---------- Create DataFrames ----------
    df_report = pd.DataFrame(ec2_inventory)

    # Fix timezone-aware datetimes for Excel
    if not df_report.empty and "Launch Time" in df_report.columns:
        df_report["Launch Time"] = pd.to_datetime(
            df_report["Launch Time"],
            errors="coerce"
        ).dt.tz_localize(None)

    # Summary sheet
    if df_report.empty:
        df_summary = pd.DataFrame(columns=[
            "Account ID",
            "Account Name",
            "Region",
            "State",
            "Instance Count"
        ])
    else:
        df_summary = (
            df_report
            .groupby(
                [
                    "Account ID",
                    "Account Name",
                    "Region",
                    "State"
                ],
                dropna=False
            )
            .size()
            .reset_index(name="Instance Count")
            .sort_values(
                [
                    "Account ID",
                    "Region",
                    "State"
                ]
            )
        )

    df_prefix_lists = pd.DataFrame(prefix_list_inventory)

    # ---------- Save to Excel ----------
    outfile = (
        f"AWS_EC2_And_PrefixLists_"
        f"{datetime.now():%Y%m%d_%H%M}.xlsx"
    )

    with pd.ExcelWriter(
        outfile,
        engine="openpyxl"
    ) as writer:

        df_report.to_excel(
            writer,
            sheet_name=OUTPUT_SHEET_NAME,
            index=False
        )

        df_summary.to_excel(
            writer,
            sheet_name=SUMMARY_SHEET_NAME,
            index=False
        )

        df_prefix_lists.to_excel(
            writer,
            sheet_name=PREFIX_LIST_SHEET_NAME,
            index=False
        )

        if errors:
            pd.DataFrame(errors).to_excel(
                writer,
                sheet_name="Errors",
                index=False
            )

    print(f"✅ Inventory saved: {outfile}")


if __name__ == "__main__":
    main()