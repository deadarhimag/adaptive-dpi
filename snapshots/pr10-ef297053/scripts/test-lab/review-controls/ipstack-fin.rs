// Build as an example next to the pinned tun2proxy manifest using its approved lock.
// The fixture exchanges individual IP packets using an in-process AF_UNIX pair.
use std::io;
use std::pin::Pin;
use std::task::{Context, Poll};
use std::time::Duration;

use ipstack::{IpStack, IpStackConfig, IpStackStream};
use tokio::io::{AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt, ReadBuf};
use tokio::net::UnixDatagram;
use tokio::time::timeout;

const FIN: u8 = 1;
const SYN: u8 = 2;
const RST: u8 = 4;
const PSH: u8 = 8;
const ACK: u8 = 16;
const FIRST: u32 = 1001;

struct Device(UnixDatagram);

impl AsyncRead for Device {
    fn poll_read(self: Pin<&mut Self>, cx: &mut Context<'_>, buf: &mut ReadBuf<'_>) -> Poll<io::Result<()>> {
        self.0.poll_recv(cx, buf)
    }
}

impl AsyncWrite for Device {
    fn poll_write(self: Pin<&mut Self>, cx: &mut Context<'_>, buf: &[u8]) -> Poll<io::Result<usize>> {
        self.0.poll_send(cx, buf)
    }

    fn poll_flush(self: Pin<&mut Self>, _: &mut Context<'_>) -> Poll<io::Result<()>> {
        Poll::Ready(Ok(()))
    }

    fn poll_shutdown(self: Pin<&mut Self>, _: &mut Context<'_>) -> Poll<io::Result<()>> {
        Poll::Ready(Ok(()))
    }
}

fn checksum(bytes: &[u8]) -> u16 {
    let mut sum = bytes.chunks(2).map(|pair| u32::from(u16::from_be_bytes([
        pair[0], pair.get(1).copied().unwrap_or(0),
    ]))).sum::<u32>();
    while sum > 0xffff {
        sum = (sum & 0xffff) + (sum >> 16);
    }
    !(sum as u16)
}

fn packet(v6: bool, seq: u32, ack: u32, flags: u8, data: &[u8]) -> Vec<u8> {
    let offset = if v6 { 40 } else { 20 };
    let length = 20 + data.len();
    let mut bytes = vec![0; offset + length];
    let (ip, tcp) = bytes.split_at_mut(offset);
    let mut pseudo = Vec::new();
    if v6 {
        ip[0] = 0x60;
        ip[4..6].copy_from_slice(&(length as u16).to_be_bytes());
        ip[6..8].copy_from_slice(&[6, 64]);
        ip[8..24].copy_from_slice(&"2001:db8::1".parse::<std::net::Ipv6Addr>().unwrap().octets());
        ip[24..40].copy_from_slice(&"2001:db8::2".parse::<std::net::Ipv6Addr>().unwrap().octets());
        pseudo.extend_from_slice(&ip[8..40]);
        pseudo.extend_from_slice(&(length as u32).to_be_bytes());
        pseudo.extend_from_slice(&[0, 0, 0, 6]);
    } else {
        ip[0] = 0x45;
        ip[2..4].copy_from_slice(&((offset + length) as u16).to_be_bytes());
        ip[8..10].copy_from_slice(&[64, 6]);
        ip[12..20].copy_from_slice(&[192, 0, 2, 1, 192, 0, 2, 2]);
        let sum = checksum(ip).to_be_bytes();
        ip[10..12].copy_from_slice(&sum);
        pseudo.extend_from_slice(&ip[12..20]);
        pseudo.extend_from_slice(&[0, 6]);
        pseudo.extend_from_slice(&(length as u16).to_be_bytes());
    }
    tcp[..4].copy_from_slice(&[0x30, 0x39, 0, 80]);
    tcp[4..8].copy_from_slice(&seq.to_be_bytes());
    tcp[8..12].copy_from_slice(&ack.to_be_bytes());
    tcp[12..16].copy_from_slice(&[0x50, flags, 0xff, 0xff]);
    tcp[20..].copy_from_slice(data);
    pseudo.extend_from_slice(tcp);
    tcp[16..18].copy_from_slice(&checksum(&pseudo).to_be_bytes());
    bytes
}

struct Observed {
    seq: u32,
    ack: u32,
    flags: u8,
    data: Vec<u8>,
}

async fn segment(peer: &UnixDatagram, v6: bool) -> io::Result<Observed> {
    let mut bytes = [0; 1536];
    let size = peer.recv(&mut bytes).await?;
    let off = if v6 { 40 } else { 20 };
    let header = usize::from(bytes[off + 12] >> 4) * 4;
    if size < off + header || header < 20 {
        return Err(io::Error::other("invalid TCP header"));
    }
    let segment = Observed {
        seq: u32::from_be_bytes(bytes[off + 4..off + 8].try_into().unwrap()),
        ack: u32::from_be_bytes(bytes[off + 8..off + 12].try_into().unwrap()),
        flags: bytes[off + 13],
        data: bytes[off + header..size].to_vec(),
    };
    println!("out seq={} ack={} flags={:02x} bytes={}", segment.seq, segment.ack, segment.flags, segment.data.len());
    Ok(segment)
}

async fn send(peer: &UnixDatagram, v6: bool, seq: u32, ack: u32, flags: u8, data: &[u8]) -> io::Result<()> {
    println!("in seq={seq} ack={ack} flags={flags:02x} bytes={}", data.len());
    peer.send(&packet(v6, seq, ack, flags, data)).await?;
    Ok(())
}

async fn ack_to(peer: &UnixDatagram, v6: bool, expected: u32) -> io::Result<()> {
    loop {
        let reply = segment(peer, v6).await?;
        if reply.flags & (FIN | RST) != 0 || reply.ack > expected {
            return Err(io::Error::other("premature FIN/RST or acknowledgement past expected sequence"));
        }
        if reply.flags & ACK != 0 && reply.ack == expected {
            return Ok(());
        }
    }
}

async fn exercise(v6: bool, name: &str, data: &[u8], mss: usize) -> io::Result<()> {
    let (device, peer) = UnixDatagram::pair()?;
    let mut config = IpStackConfig::default();
    config.mtu(1280).map_err(io::Error::other)?;
    config.packet_information(false);
    let mut stack = IpStack::new(config, Device(device));
    send(&peer, v6, FIRST - 1, 0, SYN, b"").await?;
    let syn = segment(&peer, v6).await?;
    if syn.flags != (SYN | ACK) || syn.ack != FIRST {
        return Err(io::Error::other("missing SYN-ACK"));
    }
    let local = syn.seq.wrapping_add(1);
    send(&peer, v6, FIRST, local, ACK, b"").await?;
    let IpStackStream::Tcp(mut stream) = stack.accept().await.map_err(io::Error::other)? else {
        return Err(io::Error::other("wrong accepted stream"));
    };
    let tail = data.len().min(31);
    let end = FIRST + data.len() as u32;
    if name == "fin-out-of-order" {
        send(&peer, v6, end, local, ACK | FIN, b"").await?;
    }
    if name == "gap" {
        send(&peer, v6, end - tail as u32, local, ACK | PSH, &data[data.len() - tail..]).await?;
        ack_to(&peer, v6, FIRST).await?;
    }
    let mut seq = FIRST;
    for part in data[..data.len() - tail].chunks(mss) {
        send(&peer, v6, seq, local, ACK | PSH, part).await?;
        seq += part.len() as u32;
        // A retained out-of-order tail may make the final cumulative ACK jump directly to end.
        ack_to(&peer, v6, if name == "gap" && seq == end - tail as u32 { end } else { seq }).await?;
    }
    if let Some(flags) = match name {
        "fin-data" => Some(ACK | FIN),
        "psh-fin-data" => Some(ACK | PSH | FIN),
        _ => None,
    } {
        send(&peer, v6, seq, local, flags, &data[data.len() - tail..]).await?;
    } else {
        if name != "gap" {
            send(&peer, v6, seq, local, ACK | PSH, &data[data.len() - tail..]).await?;
            ack_to(&peer, v6, end).await?;
        }
        if name == "duplicate" {
            send(&peer, v6, seq, local, ACK | PSH, &data[data.len() - tail..]).await?;
        }
        if name != "data-only" {
            send(&peer, v6, end, local, ACK | FIN, b"").await?;
        }
    }
    if name != "data-only" {
        ack_to(&peer, v6, end + 1).await?;
    }
    let mut observed = vec![0; data.len()];
    stream.read_exact(&mut observed).await?;
    if observed != data || (name != "data-only" && stream.read(&mut [0]).await? != 0) {
        return Err(io::Error::other("TCP stream did not deliver exact bytes followed by EOF"));
    }
    let response = b"reverse synthetic response";
    let peer_next = if name == "data-only" { end } else { end + 1 };
    stream.write_all(response).await?;
    let reply = segment(&peer, v6).await?;
    if reply.flags & (FIN | RST) != 0 || reply.seq != local || reply.data != response {
        return Err(io::Error::other("reverse response missing before local FIN"));
    }
    let expected_seq = local.wrapping_add(response.len() as u32);
    send(&peer, v6, peer_next, expected_seq, ACK, b"").await?;
    let (_, ()) = tokio::try_join!(stream.shutdown(), async {
        let fin = segment(&peer, v6).await?;
        if fin.flags & FIN == 0 || fin.seq != expected_seq || fin.ack != peer_next {
            return Err(io::Error::other("missing independent local FIN"));
        }
        send(&peer, v6, peer_next, expected_seq.wrapping_add(1), ACK, b"").await
    })?;
    drop(stream);
    drop(stack);
    Ok(())
}

#[tokio::main(flavor = "current_thread")]
async fn main() {
    let mut failures = 0;
    for v6 in [false, true] {
        let mss = if v6 { 1220 } else { 1240 };
        for size in [mss - 1, mss, mss + 1, 2 * mss + 17] {
            let data: Vec<u8> = (0..size).map(|index| (index % 251) as u8).collect();
            for name in ["data-only", "separate-fin", "fin-data", "psh-fin-data", "gap", "duplicate", "fin-out-of-order"] {
                println!("case IPv{} {name} bytes={size}", if v6 { 6 } else { 4 });
                match timeout(Duration::from_secs(2), exercise(v6, name, &data, mss)).await {
                    Ok(Ok(())) => println!("pass"),
                    Ok(Err(error)) => { failures += 1; println!("fail {error}"); }
                    Err(_) => { failures += 1; println!("fail deadline"); }
                }
            }
        }
    }
    println!("cases=56 failures={failures}");
    if failures > 0 {
        std::process::exit(1);
    }
}
