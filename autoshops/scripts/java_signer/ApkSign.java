import com.android.apksig.ApkSigner;
import com.android.apksig.ApkVerifier;

import java.io.File;
import java.io.FileInputStream;
import java.security.KeyStore;
import java.security.PrivateKey;
import java.security.cert.Certificate;
import java.security.cert.X509Certificate;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;

/**
 * Official apksig-based APK signer/verifier wrapper.
 * sign   : ApkSign sign <in.apk> <out.apk> <keystore.p12> <pass> <alias>
 * verify : ApkSign verify <app.apk> [minPlatform]
 */
public class ApkSign {
    public static void main(String[] a) throws Exception {
        if (a.length < 2) {
            System.err.println("usage: ApkSign sign <in> <out> <keystore> <pass> <alias>\n"
                    + "       ApkSign verify <apk> [minPlatform]");
            System.exit(2);
        }
        if (a[0].equals("sign")) {
            String in = a[1], out = a[2], ks = a[3], pass = a[4], alias = a[5];
            KeyStore store = KeyStore.getInstance("PKCS12");
            try (FileInputStream fis = new FileInputStream(ks)) {
                store.load(fis, pass.toCharArray());
            }
            PrivateKey key = (PrivateKey) store.getKey(alias, pass.toCharArray());
            Certificate[] chain = store.getCertificateChain(alias);
            List<X509Certificate> certs = new ArrayList<>();
            for (Certificate c : chain) {
                certs.add((X509Certificate) c);
            }
            ApkSigner.SignerConfig sc = new ApkSigner.SignerConfig.Builder(
                    alias, key, certs).build();
            new ApkSigner.Builder(Arrays.asList(sc))
                    .setInputApk(new File(in))
                    .setOutputApk(new File(out))
                    .setV1SigningEnabled(true)
                    .setV2SigningEnabled(true)
                    .setV3SigningEnabled(true)
                    .setCreatedBy("1.0 (Auto Payment)")
                    .build()
                    .sign();
            System.out.println("SIGN OK (v1+v2+v3)");
        } else {
            int minPlatform = a.length > 2 ? Integer.parseInt(a[2]) : 21;
            ApkVerifier.Result r = new ApkVerifier.Builder(new File(a[1]))
                    .setMinCheckedPlatformVersion(minPlatform)
                    .build()
                    .verify();
            System.out.println("verified=" + r.isVerified()
                    + " v1=" + r.isVerifiedUsingV1Scheme()
                    + " v2=" + r.isVerifiedUsingV2Scheme()
                    + " v3=" + r.isVerifiedUsingV3Scheme());
            for (Object e : r.getErrors()) System.out.println("ERROR: " + e);
            for (Object w : r.getWarnings()) System.out.println("WARN: " + w);
            System.exit(r.isVerified() ? 0 : 3);
        }
    }
}
