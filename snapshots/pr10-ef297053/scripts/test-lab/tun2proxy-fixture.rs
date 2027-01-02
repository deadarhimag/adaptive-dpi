//! Linux test entry point for the pinned tun2proxy library.

use std::fs::File;
use std::io::Read;
use std::os::fd::FromRawFd;

use tokio_util::sync::CancellationToken;
use tun2proxy::{ArgDns, Args, BoxError, ProxyParameters, general_run_async};

fn main() -> Result<(), BoxError> {
    if std::env::var("ADPI_RUST_DIAGNOSTIC").as_deref() == Ok("1") {
        env_logger::Builder::new()
            .parse_filters("warn,tun2proxy=debug,ipstack=debug,tun=debug")
            .try_init()?;
    }
    let command: Vec<String> = std::env::args().skip(1).collect();
    let [tun, control, port, mtu, family] = command.as_slice() else {
        return Err("expected TUN FD, stop FD, SOCKS port, MTU and family".into());
    };
    let (tun, control, port, mtu) = (tun.parse::<i32>()?, control.parse::<i32>()?, port.parse::<u16>()?, mtu.parse::<u16>()?);
    if tun < 3 || control < 3 || tun == control || port == 0 || mtu != 1280 {
        return Err("invalid closed fixture parameters".into());
    }

    let mut args = Args::default();
    args.setup = false;
    args.tun_fd = Some(tun);
    args.close_fd_on_drop = Some(true);
    args.ipv6_enabled = match family.as_str() {
        "IPv4" => false,
        "IPv6" => true,
        _ => return Err("unknown fixture family".into()),
    };
    args.proxy = ProxyParameters::try_from(format!("socks5://127.0.0.1:{port}").as_str())?;
    args.dns = ArgDns::Direct;
    args.dns_addr = if args.ipv6_enabled { "2001:db8::2" } else { "192.0.2.2" }.parse()?;
    args.mtu = mtu;

    let stop = CancellationToken::new();
    let signal = stop.clone();
    std::thread::spawn(move || {
        // The parent passes one independent read descriptor from its stop pipe.
        let mut reader = unsafe { File::from_raw_fd(control) };
        let mut request = [0];
        if reader.read_exact(&mut request).is_ok() && request[0] == b'q' {
            signal.cancel();
        }
    });
    let runtime = tokio::runtime::Builder::new_multi_thread().enable_all().build()?;
    runtime.block_on(general_run_async(args, mtu, true, stop.clone()))?;
    if !stop.is_cancelled() {
        return Err("transport exited before the fixture requested Stop".into());
    }
    println!("stopObserved=1");
    Ok(())
}
