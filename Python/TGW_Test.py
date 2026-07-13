import boto3
import pandas as pd
from datetime import datetime
from botocore.exceptions import ClientError

# ---------- Config ----------
REGIONS = ["us-east-1", "us-east-2", "us-west-1", "us-west-2"]
PROFILES_FILE = "profiles.txt"
OUTPUT_SHEET_NAME = "Private_TGW_Routes"
SUMMARY_SHEET_NAME = "TargetType_Count_By_RT"

# SHEET NAMES
VPC_INVENTORY_SHEET_NAME = "VPC_Inventory"
NO_VPC_ACCOUNTS_SHEET_NAME = "NO_VPC_ACCOUNTS"


def get_name_tag(tags):
    if not tags:
        return ""
    for t in tags:
        if t.get("Key", "").lower() == "name":
            return t.get("Value", "")
    return ""


def dedupe_preserve_order(items):
    seen = set()
    out = []
    for x in items:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out


def get_all_ipv4_vpc_cidrs(vpc: dict) -> list:
    """
    Returns ALL associated IPv4 CIDRs for a VPC (primary + any secondary).
    Secondary CIDRs are in Vpc['CidrBlockAssociationSet'].
    """
    cidrs = []

    primary = vpc.get("CidrBlock")
    if primary:
        cidrs.append(primary)

    for assoc in (vpc.get("CidrBlockAssociationSet") or []):
        state = (assoc.get("CidrBlockState") or {}).get("State", "")
        cidr = assoc.get("CidrBlock")
        if cidr and state == "associated":
            cidrs.append(cidr)

    return dedupe_preserve_order([c.strip() for c in cidrs if c])


def is_private_route(route: dict) -> bool:
    """
    Private routes: exclude Internet-facing default routes to IGW and local.
    - Exclude: 0.0.0.0/0 -> igw-*
    - Exclude: ::/0 -> igw-*
    - Exclude: local target
    """
    dest = route.get("DestinationCidrBlock") or route.get("DestinationIpv6CidrBlock") or ""
    gw = route.get("GatewayId") or ""
    if dest in ("0.0.0.0/0", "::/0") and gw.startswith("igw-"):
        return False
    if route.get("GatewayId") == "local":
        return False
    return True


def classify_shared_standalone_awsdefault_vpc(vpc_cidr: str) -> str:
    """
    Returns one of:
    - Nebula Prod
    - Nebula Dev
    - Nebula Stage
    - Nebula Sandbox
    - AWS Default
    - Standalone
    """
    cidr = (vpc_cidr or "").strip()

    aws_default_cidrs = {"172.31.0.0/16", "172.30.0.0/16", "172.16.0.0/16"}
    if cidr in aws_default_cidrs:
        return "AWS Default"

    nebula_prod = {"100.67.0.0/18", "100.107.0.0/18", "100.68.0.0/18", "100.108.0.0/18"}
    nebula_stage = {"100.67.64.0/18", "100.107.64.0/18", "100.68.64.0/18", "100.108.64.0/18"}
    nebula_dev = {"100.67.128.0/18", "100.107.128.0/18", "100.68.128.0/18", "100.108.128.0/18"}
    nebula_sandbox = {"100.67.240.0/20", "100.107.240.0/20", "100.68.240.0/20", "100.108.240.0/20"}

    if cidr in nebula_prod:
        return "Nebula Prod"
    if cidr in nebula_dev:
        return "Nebula Dev"
    if cidr in nebula_stage:
        return "Nebula Stage"
    if cidr in nebula_sandbox:
        return "Nebula Sandbox"
    return "Standalone"


def main():
    # ---------- Read profiles ----------
    try:
        with open(PROFILES_FILE) as f:
            profiles = [l.strip() for l in f if l.strip()]
    except FileNotFoundError:
        print("profiles.txt not found.")
        return

    print(f"\nTotal profiles found: {len(profiles)}\n")

    combined_data = []
    errors = []

    vpc_inventory_rows = []
    no_vpc_accounts_rows = []

    # ---------- Loop profiles ----------
    for idx, profile in enumerate(profiles, 1):
        print(f"Processing profile: {profile} ({idx}/{len(profiles)})")

        try:
            session = boto3.Session(profile_name=profile)
            sts = session.client("sts")
            account_id = sts.get_caller_identity()["Account"]
        except Exception as e:
            print(f"  ⚠️ Skipping profile '{profile}' due to error: {e}")
            errors.append({"Profile": profile, "Region": "", "Step": "session/sts", "Error": str(e)})
            continue

        regions_ok = set()
        region_has_custom_vpc = {r: False for r in REGIONS}
        region_default_vpcs = {r: [] for r in REGIONS}  # list of dicts {VPC ID, VPC CIDR} (1 row per CIDR)

        # ---------- Loop regions ----------
        for region in REGIONS:
            print(f"  → Region: {region}")
            try:
                ec2 = session.client("ec2", region_name=region)

                # ---------------- VPCs ----------------
                vpc_is_default = {}
                vpc_id_to_name = {}

                try:
                    vpcs = ec2.describe_vpcs().get("Vpcs", [])
                    regions_ok.add(region)

                    for v in vpcs:
                        vid = v.get("VpcId")
                        is_def = bool(v.get("IsDefault", False))

                        vpc_is_default[vid] = is_def
                        vpc_id_to_name[vid] = get_name_tag(v.get("Tags")) or "No Name"

                        # For NO_VPC_ACCOUNTS logic
                        if not is_def:
                            region_has_custom_vpc[region] = True

                        # ✅ NEW: one row per CIDR (instead of comma-separated in one cell)
                        all_vpc_cidrs = get_all_ipv4_vpc_cidrs(v)
                        if not all_vpc_cidrs:
                            all_vpc_cidrs = ["N/A"]

                        for cidr in all_vpc_cidrs:
                            # NO_VPC_ACCOUNTS only collects default VPC CIDRs
                            if is_def:
                                region_default_vpcs[region].append({"VPC ID": vid or "N/A", "VPC CIDR": cidr})

                            # VPC Inventory row (one row per CIDR)
                            vpc_inventory_rows.append({
                                "Account ID": account_id,
                                "Account name": profile,
                                "Region": region,
                                "VPC ID": vid or "N/A",
                                "VPC CIDR": cidr,
                                "default or custom": "default" if is_def else "custom",
                                "Shared/Standalone/AWS Default VPC": classify_shared_standalone_awsdefault_vpc(cidr),
                            })

                except ClientError as e:
                    errors.append({"Profile": profile, "Region": region, "Step": "describe_vpcs", "Error": str(e)})
                    vpcs = []

                # ---------------- Subnets: build maps (EXCLUDE default VPC subnets) ----------------
                subnet_id_to_cidr = {}
                subnet_id_to_vpc = {}
                subnet_id_to_name = {}
                subnet_id_to_map_public_ip = {}

                try:
                    subnets = ec2.describe_subnets().get("Subnets", [])
                    for s in subnets:
                        sid = s.get("SubnetId")
                        vpc_id = s.get("VpcId", "N/A")

                        if vpc_is_default.get(vpc_id, False):
                            continue

                        subnet_id_to_cidr[sid] = s.get("CidrBlock", "N/A")
                        subnet_id_to_vpc[sid] = vpc_id
                        subnet_id_to_name[sid] = get_name_tag(s.get("Tags")) or "No Name"
                        subnet_id_to_map_public_ip[sid] = bool(s.get("MapPublicIpOnLaunch", False))
                except ClientError as e:
                    errors.append({"Profile": profile, "Region": region, "Step": "describe_subnets", "Error": str(e)})

                # ---------------- Transit Gateways ----------------
                try:
                    tgws = ec2.describe_transit_gateways().get("TransitGateways", [])
                except ClientError:
                    tgws = []

                tgw_map = {}
                for t in tgws:
                    tgw_id = t.get("TransitGatewayId", "")
                    tgw_map[tgw_id] = {
                        "TGW Name": get_name_tag(t.get("Tags")),
                        "TGW State": t.get("State", "N/A"),
                        "TGW OwnerId": t.get("OwnerId", "N/A"),
                    }

                # ---------------- TGW Attachments ----------------
                tgw_to_attachment_ids = {}
                attachment_id_to_assoc_tgw_rt = {}
                try:
                    attachments = ec2.describe_transit_gateway_attachments().get("TransitGatewayAttachments", [])
                    for att in attachments:
                        tid = att.get("TransitGatewayId")
                        att_id = att.get("TransitGatewayAttachmentId", "")

                        if tid:
                            tgw_to_attachment_ids.setdefault(tid, []).append(att_id)

                        assoc = att.get("Association") or {}
                        assoc_rt_id = assoc.get("TransitGatewayRouteTableId", "")
                        if att_id:
                            attachment_id_to_assoc_tgw_rt[att_id] = assoc_rt_id
                except ClientError:
                    pass

                # ---------------- Route Tables ----------------
                route_tables = ec2.describe_route_tables().get("RouteTables", [])

                rt_id_to_name = {}
                for rt in route_tables:
                    rt_id_to_name[rt.get("RouteTableId", "N/A")] = get_name_tag(rt.get("Tags")) or "No Name"

                route_tables = [rt for rt in route_tables if not vpc_is_default.get(rt.get("VpcId"), False)]

                main_rt_by_vpc = {}
                for rt in route_tables:
                    vpc_id = rt.get("VpcId", "N/A")
                    for assoc in rt.get("Associations", []):
                        state = (assoc.get("AssociationState") or {}).get("State", "")
                        if assoc.get("Main") is True and state == "associated":
                            main_rt_by_vpc[vpc_id] = rt.get("RouteTableId")

                subnet_to_rt = {}
                for rt in route_tables:
                    rt_id = rt.get("RouteTableId")
                    for assoc in rt.get("Associations", []):
                        state = (assoc.get("AssociationState") or {}).get("State", "")
                        subnet_id = assoc.get("SubnetId")
                        if subnet_id and state == "associated" and subnet_id in subnet_id_to_vpc:
                            subnet_to_rt[subnet_id] = rt_id

                rt_to_subnets = {}
                for sid, rt_id in subnet_to_rt.items():
                    rt_to_subnets.setdefault(rt_id, set()).add(sid)

                for sid, vpc_id in subnet_id_to_vpc.items():
                    if sid in subnet_to_rt:
                        continue
                    main_rt = main_rt_by_vpc.get(vpc_id)
                    if main_rt:
                        rt_to_subnets.setdefault(main_rt, set()).add(sid)

                for rt in route_tables:
                    rt_id = rt.get("RouteTableId", "N/A")
                    vpc_id = rt.get("VpcId", "N/A")

                    if vpc_is_default.get(vpc_id, False):
                        continue

                    vpc_name = vpc_id_to_name.get(vpc_id, "No Name")
                    rt_name = rt_id_to_name.get(rt_id, "No Name")

                    subnet_ids_for_rt = sorted(list(rt_to_subnets.get(rt_id, set())))

                    private_subnet_ids_for_rt = [
                        sid for sid in subnet_ids_for_rt
                        if not subnet_id_to_map_public_ip.get(sid, False)
                    ]

                    if not private_subnet_ids_for_rt:
                        continue

                    subnet_ids_str = ", ".join(private_subnet_ids_for_rt)

                    subnet_names = [subnet_id_to_name.get(sid, "No Name") for sid in private_subnet_ids_for_rt]
                    subnet_names_unique = dedupe_preserve_order(subnet_names)
                    subnet_names_str = ", ".join(subnet_names_unique) if subnet_names_unique else "N/A"

                    cidrs = [subnet_id_to_cidr.get(sid, "N/A") for sid in private_subnet_ids_for_rt]
                    cidrs_unique = dedupe_preserve_order([c for c in cidrs if c and c != "N/A"])
                    cidrs_str = ", ".join(cidrs_unique) if cidrs_unique else "N/A"

                    for route in rt.get("Routes", []):
                        if not is_private_route(route):
                            continue

                        destination = (
                            route.get("DestinationCidrBlock")
                            or route.get("DestinationIpv6CidrBlock")
                            or "N/A"
                        )

                        target_type = "local"
                        target_id = "local"

                        if route.get("TransitGatewayId"):
                            target_type = "tgw"
                            target_id = route.get("TransitGatewayId")
                        elif route.get("GatewayId"):
                            target_type = "gateway"
                            target_id = route.get("GatewayId")
                        elif route.get("NatGatewayId"):
                            target_type = "natgw"
                            target_id = route.get("NatGatewayId")
                        elif route.get("VpcPeeringConnectionId"):
                            target_type = "pcx"
                            target_id = route.get("VpcPeeringConnectionId")
                        elif route.get("NetworkInterfaceId"):
                            target_type = "eni"
                            target_id = route.get("NetworkInterfaceId")
                        elif route.get("InstanceId"):
                            target_type = "instance"
                            target_id = route.get("InstanceId")

                        tgw_id = route.get("TransitGatewayId", "")
                        tgw_name = tgw_map.get(tgw_id, {}).get("TGW Name", "") if tgw_id else ""
                        tgw_state = tgw_map.get(tgw_id, {}).get("TGW State", "") if tgw_id else ""
                        tgw_owner = tgw_map.get(tgw_id, {}).get("TGW OwnerId", "") if tgw_id else ""

                        tgw_attachments_list = [x for x in tgw_to_attachment_ids.get(tgw_id, []) if x] if tgw_id else []
                        tgw_attachments = ", ".join(tgw_attachments_list) if tgw_id else ""

                        assoc_rt_ids = []
                        for att_id in tgw_attachments_list:
                            rt_associated = attachment_id_to_assoc_tgw_rt.get(att_id, "")
                            if rt_associated:
                                assoc_rt_ids.append(rt_associated)
                        assoc_rt_ids = dedupe_preserve_order(assoc_rt_ids)
                        assoc_rt_ids_str = ", ".join(assoc_rt_ids) if assoc_rt_ids else ""

                        combined_data.append({
                            "Account ID": account_id,
                            "Account Name (Profile)": profile,
                            "Region": region,

                            "VPC ID": vpc_id,
                            "VPC Name": vpc_name,

                            "Route Table Name": rt_name,
                            "RouteTableId": rt_id,

                            "Associated Subnet IDs (Private)": subnet_ids_str,
                            "Associated Subnet Names (Private)": subnet_names_str,
                            "Associated Subnet CIDRs (Private)": cidrs_str,

                            "Destination": destination,
                            "Target Type": target_type,
                            "Target ID": target_id,

                            "TGW ID": tgw_id or "",
                            "TGW Name": tgw_name or "",
                            "TGW State": tgw_state or "",
                            "TGW OwnerId": tgw_owner or "",
                            "TGW Attachment IDs (visible in acct)": tgw_attachments or "",
                            "Association route table ID": assoc_rt_ids_str,
                        })

            except Exception as e:
                print(f"    Error in region {region}: {e}")
                errors.append({"Profile": profile, "Region": region, "Step": "region_loop", "Error": str(e)})
                continue

        # ---------- NO_VPC_ACCOUNTS rows ----------
        if regions_ok == set(REGIONS) and all(not region_has_custom_vpc[r] for r in REGIONS):
            for r in REGIONS:
                for dvpc in region_default_vpcs.get(r, []):
                    no_vpc_accounts_rows.append({
                        "Account ID": account_id,
                        "Account Name": profile,
                        "Regions": r,
                        "VPC ID": dvpc.get("VPC ID", "N/A"),
                        "VPC CIDR": dvpc.get("VPC CIDR", "N/A"),
                    })

    print("\nCompleted fetching PRIVATE routes for DEDICATED VPCs only.\n")

    # ---------- Sheets ----------
    df_report = pd.DataFrame(combined_data)

    if df_report.empty:
        df_summary = pd.DataFrame(columns=[
            "Account ID", "Account Name (Profile)", "Region", "VPC ID", "Route Table Name", "Target Type", "Route Count"
        ])
    else:
        df_summary = (
            df_report
            .groupby(["Account ID", "Account Name (Profile)", "Region", "VPC ID", "Route Table Name", "Target Type"], dropna=False)
            .size()
            .reset_index(name="Route Count")
            .sort_values(
                ["Account ID", "Account Name (Profile)", "Region", "VPC ID", "Route Table Name", "Route Count"],
                ascending=[True, True, True, True, True, False],
            )
        )

    df_vpc_inventory = pd.DataFrame(vpc_inventory_rows).reindex(columns=[
        "Account ID",
        "Account name",
        "Region",
        "VPC ID",
        "VPC CIDR",
        "default or custom",
        "Shared/Standalone/AWS Default VPC",
    ])
    if not df_vpc_inventory.empty:
        df_vpc_inventory = df_vpc_inventory.drop_duplicates(
            subset=[
                "Account ID",
                "Account name",
                "Region",
                "VPC ID",
                "VPC CIDR",
                "default or custom",
                "Shared/Standalone/AWS Default VPC",
            ]
        )

    df_no_vpc_accounts = pd.DataFrame(no_vpc_accounts_rows).reindex(columns=[
        "Account ID",
        "Account Name",
        "Regions",
        "VPC ID",
        "VPC CIDR",
    ])
    if not df_no_vpc_accounts.empty:
        df_no_vpc_accounts = df_no_vpc_accounts.drop_duplicates()

    # ---------- Save to Excel ----------
    outfile = f"AWS_TGW_{datetime.now():%Y%m%d_%H%M}.xlsx"
    with pd.ExcelWriter(path=outfile, engine="openpyxl") as writer:
        df_report.to_excel(writer, sheet_name=OUTPUT_SHEET_NAME, index=False)
        df_summary.to_excel(writer, sheet_name=SUMMARY_SHEET_NAME, index=False)
        df_vpc_inventory.to_excel(writer, sheet_name=VPC_INVENTORY_SHEET_NAME, index=False)
        df_no_vpc_accounts.to_excel(writer, sheet_name=NO_VPC_ACCOUNTS_SHEET_NAME, index=False)

        if errors:
            pd.DataFrame(errors).to_excel(writer, sheet_name="Errors", index=False)

    print(f"✅ Inventory saved: {outfile}")


if __name__ == "__main__":
    main()