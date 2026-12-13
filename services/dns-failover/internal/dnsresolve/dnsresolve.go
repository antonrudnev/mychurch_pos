package dnsresolve

import (
	"context"
	"fmt"
	"net"
	"time"
)

func ResolveIPv4(ctx context.Context, host string) (string, error) {
	lookupCtx, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()

	addresses, err := net.DefaultResolver.LookupIP(lookupCtx, "ip4", host)
	if err != nil {
		return "", fmt.Errorf("resolve IPv4 for %q: %w", host, err)
	}
	for _, ip := range addresses {
		if ipv4 := ip.To4(); ipv4 != nil {
			return ipv4.String(), nil
		}
	}
	return "", fmt.Errorf("no IPv4 address found for %q", host)
}
