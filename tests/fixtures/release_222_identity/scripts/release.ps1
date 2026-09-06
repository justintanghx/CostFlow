# Historical immutable-version guard input; never executed.
if ($bakedVersion -ne $Version) { throw "committed version mismatch" }
