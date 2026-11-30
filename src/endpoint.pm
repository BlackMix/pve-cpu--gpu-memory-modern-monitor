# BEGIN PVE-HARDWARE-MONITOR
__PACKAGE__->register_method({
    name => 'mixdev_hardware_monitor',
    path => 'hardware-monitor',
    method => 'GET',
    proxyto => 'node',
    permissions => { check => ['perm', '/nodes/{node}', ['Sys.Audit']] },
    description => 'Read local hardware monitor snapshot.',
    parameters => {
        additionalProperties => 0,
        properties => { node => get_standard_option('pve-node') },
    },
    returns => { type => 'object', additionalProperties => 1 },
    code => sub {
        my ($param) = @_;
        my $path = '/run/pve-hardware-monitor/metrics.json';
        my $raw = eval { PVE::Tools::file_get_contents($path, 1024*1024) };
        die "Hardware monitor snapshot unavailable\n" if $@ || !defined($raw);
        my $data = eval { JSON::decode_json($raw) };
        die "Hardware monitor snapshot invalid\n" if $@ || ref($data) ne 'HASH';
        die "Hardware monitor snapshot stale\n" if !defined($data->{timestamp}) || time() - $data->{timestamp} > 15;
        return $data;
    },
});
__PACKAGE__->register_method({
    name => 'mixdev_lxc_hardware_monitor',
    path => 'hardware-monitor-lxc',
    method => 'GET',
    proxyto => 'node',
    protected => 1,
    permissions => { check => ['perm', '/vms/{vmid}', ['VM.Audit']] },
    description => 'Read local LXC hardware metrics (container scope).',
    parameters => {
        additionalProperties => 0,
        properties => { node => get_standard_option('pve-node'), vmid => get_standard_option('pve-vmid') },
    },
    returns => { type => 'object', additionalProperties => 1 },
    code => sub {
        my ($param) = @_;
        my $id = $param->{vmid};
        die "Invalid container ID\n" unless defined($id) && $id =~ /\A[0-9]+\z/;
        my $conf = "/etc/pve/local/lxc/$id.conf";
        die "Container not found on this node\n" unless -f $conf;
        require Digest::SHA;
        my $config = PVE::Tools::file_get_contents($conf, 1024*1024);
        my $raw = PVE::Tools::file_get_contents("/run/pve-hardware-monitor/lxc/$id.json", 1024*1024);
        my $data = eval { JSON::decode_json($raw) };
        die "Container snapshot unavailable\n" if $@ || ref($data) ne 'HASH';
        die "Container snapshot stale\n" unless defined($data->{timestamp}) && abs(time() - $data->{timestamp}) <= 15;
        die "Container snapshot mismatch\n" unless ($data->{scope} // '') eq 'lxc' && ($data->{vmid} // -1) == $id
            && ($data->{config_sha256} // '') eq Digest::SHA::sha256_hex($config);
        delete $data->{config_sha256};
        return $data;
    },
});
# END PVE-HARDWARE-MONITOR
