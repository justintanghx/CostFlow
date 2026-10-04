function Check-Leaf($Certificate) {
    Set-SigningDiagnosticStep 'leaf-extensions' 'LEAF_EXTENSIONS_REJECTED'
    $eku = @($Certificate.Extensions | Where-Object { $_.Oid.Value -eq '2.5.29.37' })
    $constraints = @($Certificate.Extensions | Where-Object { $_.Oid.Value -eq '2.5.29.19' })
    # Policy subject/issuer are the existing CN labels, not complete rendered
    # DNs. The complete certificate identity remains pinned by its raw DER hash.
    Set-SigningDiagnosticStep 'leaf-identity' 'LEAF_IDENTITY_REJECTED'
    if ($Certificate.Thumbprint -cne $policy.signer.thumbprint -or
        (Hash-Bytes $Certificate.RawData) -cne $policy.signer.certificate_sha256) { throw 'Leaf identity rejected' }
    Set-SigningDiagnosticStep 'leaf-name' 'LEAF_NAME_REJECTED'
    if (('CN=' + $Certificate.GetNameInfo([Security.Cryptography.X509Certificates.X509NameType]::SimpleName,$false)) -cne $policy.signer.subject -or
        ('CN=' + $Certificate.GetNameInfo([Security.Cryptography.X509Certificates.X509NameType]::SimpleName,$true)) -cne $policy.signer.issuer) { throw 'Leaf name rejected' }
    Set-SigningDiagnosticStep 'leaf-constraints' 'LEAF_CONSTRAINTS_REJECTED'
    if ($constraints.Count -ne 1 -or $constraints[0].CertificateAuthority) { throw 'Leaf constraints rejected' }
    Set-SigningDiagnosticStep 'leaf-eku' 'LEAF_EKU_REJECTED'
    if ($eku.Count -ne 1 -or '1.3.6.1.5.5.7.3.3' -notin @($eku[0].EnhancedKeyUsages.Value)) { throw 'Leaf EKU rejected' }
    Set-SigningDiagnosticStep 'leaf-validity' 'LEAF_VALIDITY_REJECTED'
    if ($Certificate.NotBefore.ToUniversalTime() -gt [DateTime]::UtcNow -or
        $Certificate.NotAfter.ToUniversalTime() -le [DateTime]::UtcNow) { throw 'Leaf validity rejected' }
}
