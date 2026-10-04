# Qualified public format parser only; no owner handoff commands.
$formatSource = @'
using System;
using System.Collections.Generic;
namespace CostFlow.OwnerHandoff {
public static class PfxFormat {
    sealed class Node {
        internal byte Tag; internal byte[] Bytes; internal int Start, End;
        internal List<Node> Items() {
            var result = new List<Node>(); int at = Start;
            while (at < End) { if (result.Count >= 128) throw new FormatException(); result.Add(Read(Bytes, ref at, End)); }
            if (at != End) throw new FormatException(); return result;
        }
        internal byte[] Value() { var result = new byte[End-Start]; Array.Copy(Bytes, Start, result, 0, result.Length); return result; }
    }
    static Node Read(byte[] data, ref int at, int limit) {
        if (at + 2 > limit) throw new FormatException(); byte tag = data[at++];
        if ((tag & 31) == 31) throw new FormatException(); int length = data[at++];
        if ((length & 128) != 0) {
            int count = length & 127; if (count == 0 || count > 4 || at + count > limit || data[at] == 0) throw new FormatException();
            length = 0; for (int i=0; i<count; i++) { if (length > 36864) throw new FormatException(); length = checked(length*256+data[at++]); }
            if (length < 128) throw new FormatException();
        }
        if (length < 0 || length > 36864 || length > limit-at) throw new FormatException();
        var node = new Node { Tag=tag, Bytes=data, Start=at, End=at+length }; at += length; return node;
    }
    static Node Whole(byte[] data, byte tag) { int at=0; var node=Read(data,ref at,data.Length); if(at!=data.Length || node.Tag!=tag) throw new FormatException(); return node; }
    static List<Node> Seq(Node node) { if(node.Tag!=48) throw new FormatException(); return node.Items(); }
    static Node Explicit(Node node) { if(node.Tag!=160) throw new FormatException(); var xs=node.Items(); if(xs.Count!=1) throw new FormatException(); return xs[0]; }
    static bool Oid(Node node, string hex) { return node.Tag==6 && BitConverter.ToString(node.Value()).Replace("-","")==hex; }
    static int Integer(Node node) { if(node.Tag!=2 || node.End==node.Start || node.End-node.Start>4 || (node.Bytes[node.Start]&128)!=0) throw new FormatException(); int n=0; for(int i=node.Start;i<node.End;i++) n=checked(n*256+node.Bytes[i]); return n; }
    static void Algorithm(Node node) {
        var alg=Seq(node); if(alg.Count!=2 || !Oid(alg[0],"2A864886F70D01050D")) throw new FormatException(); // PBES2
        var p=Seq(alg[1]); if(p.Count!=2) throw new FormatException(); var k=Seq(p[0]);
        if(k.Count!=2 || !Oid(k[0],"2A864886F70D01050C")) throw new FormatException(); // PBKDF2
        var kp=Seq(k[1]); if(kp.Count<3 || kp.Count>4 || kp[0].Tag!=4 || kp[0].End-kp[0].Start<8 || Integer(kp[1])<1) throw new FormatException();
        int prf=2; if(kp[2].Tag==2) { if(Integer(kp[2])!=32) throw new FormatException(); prf++; }
        if(prf!=kp.Count-1) throw new FormatException(); var h=Seq(kp[prf]);
        if(h.Count<1 || h.Count>2 || !Oid(h[0],"2A864886F70D0209") || (h.Count==2 && (h[1].Tag!=5 || h[1].End!=h[1].Start))) throw new FormatException(); // HMAC SHA256
        var c=Seq(p[1]); if(c.Count!=2 || !Oid(c[0],"60864801650304012A") || c[1].Tag!=4 || c[1].End-c[1].Start!=16) throw new FormatException(); // AES256 CBC
    }
    public static bool Check(byte[] data) {
        if(data==null || data.Length==0 || data.Length>36864) throw new FormatException();
        var pfx=Seq(Whole(data,48)); if(pfx.Count!=3 || Integer(pfx[0])!=3) throw new FormatException();
        var outer=Seq(pfx[1]); if(outer.Count!=2 || !Oid(outer[0],"2A864886F70D010701")) throw new FormatException();
        var octets=Explicit(outer[1]); if(octets.Tag!=4) throw new FormatException();
        var mac=Seq(pfx[2]); if(mac.Count<2 || mac.Count>3 || mac[1].Tag!=4 || mac[1].End-mac[1].Start<8 || (mac.Count==3 && Integer(mac[2])<1)) throw new FormatException();
        var digest=Seq(mac[0]); if(digest.Count!=2 || digest[1].Tag!=4 || digest[1].End-digest[1].Start!=32) throw new FormatException();
        var dh=Seq(digest[0]); if(dh.Count<1 || dh.Count>2 || !Oid(dh[0],"608648016503040201") || (dh.Count==2 && (dh[1].Tag!=5 || dh[1].End!=dh[1].Start))) throw new FormatException();
        var contents=Seq(Whole(octets.Value(),48)); if(contents.Count<1 || contents.Count>4) throw new FormatException(); int keys=0;
        foreach(var content in contents) {
            var ci=Seq(content); if(ci.Count!=2) throw new FormatException(); var value=Explicit(ci[1]);
            if(Oid(ci[0],"2A864886F70D010701")) {
                if(value.Tag!=4) throw new FormatException(); var bags=Seq(Whole(value.Value(),48));
                foreach(var bag in bags) {
                    var b=Seq(bag); if(b.Count<2 || b.Count>3) throw new FormatException();
                    if(b.Count==3 && b[2].Tag!=49) throw new FormatException(); // extended bag properties are allowed
                    if(Oid(b[0],"2A864886F70D010C0A0102")) {
                        var encrypted=Seq(Explicit(b[1])); if(encrypted.Count!=2 || encrypted[1].Tag!=4 || encrypted[1].End-encrypted[1].Start<16 || (encrypted[1].End-encrypted[1].Start)%16!=0) throw new FormatException();
                        Algorithm(encrypted[0]); keys++;
                    } else if(!Oid(b[0],"2A864886F70D010C0A0103")) throw new FormatException(); // certificate bag only; reject plaintext keyBag
                }
            } else if(Oid(ci[0],"2A864886F70D010706")) {
                var encrypted=Seq(value); if(encrypted.Count!=2 || Integer(encrypted[0])!=0) throw new FormatException();
                var ec=Seq(encrypted[1]); if(ec.Count!=3 || !Oid(ec[0],"2A864886F70D010701") || ec[2].Tag!=128 || ec[2].End-ec[2].Start<16 || (ec[2].End-ec[2].Start)%16!=0) throw new FormatException(); Algorithm(ec[1]);
            } else throw new FormatException();
        }
        if(keys!=1) throw new FormatException(); return true;
    }
}
}
'@
