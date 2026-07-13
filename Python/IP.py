import ipaddress

def calculate_vpc_cidr(subnet_list):
    """
    Calculate the smallest VPC CIDR range
    from given subnet CIDRs and display:
      - Usable IP range
      - Total IPs
      - Usable IP count
    """

    # Convert subnet strings to network objects
    networks = [ipaddress.ip_network(subnet) for subnet in subnet_list]

    # Find minimum and maximum IPs
    min_ip = min(network.network_address for network in networks)
    max_ip = max(network.broadcast_address for network in networks)

    # Calculate summarized VPC CIDR(s)
    vpc_ranges = list(ipaddress.summarize_address_range(min_ip, max_ip))

    print("Input Subnets:")
    for subnet in subnet_list:
        print(f"  - {subnet}")

    print("\nCalculated VPC CIDR Range(s):")

    for cidr in vpc_ranges:
        total_ips = cidr.num_addresses

        # AWS reserves 5 IPs per subnet/VPC subnet
        usable_ips = total_ips - 5 if total_ips >= 5 else 0

        # Get usable IP range
        all_hosts = list(cidr.hosts())

        if all_hosts:
            first_usable = all_hosts[0]
            last_usable = all_hosts[-1]
        else:
            first_usable = "N/A"
            last_usable = "N/A"

        print(f"\nCIDR Range       : {cidr}")
        print(f"Total IPs        : {total_ips}")
        print(f"Usable IPs (AWS) : {usable_ips}")
        print(f"Usable Range     : {first_usable} - {last_usable}")


# Example Usage
subnets = [
    "100.67.160.0/21",
    "100.67.168.0/21",
    "100.67.176.0/21"
]

calculate_vpc_cidr(subnets)