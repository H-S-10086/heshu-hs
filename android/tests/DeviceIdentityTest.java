package io.heshu.hs;

/**
 * DeviceIdentity 固定向量单测（纯 JVM）。
 *
 * 期望值是 SHA-256(androidId + "|" + packageName) 的前 32 位 hex，
 * 与 PC 端 hs_protocol.device_hello.deviceId 的 ^[0-9a-f]{32}$ 约束对齐。
 */
public final class DeviceIdentityTest {

    private static int checks = 0;

    public static void main(String[] args) {
        // 1) 已知向量（Android 典型 ANDROID_ID）
        eq("HASH_KNOWN", "886886a5998b65464b8726a282fcc6ab",
                DeviceIdentity.hash("9774d56d682e549c", "io.heshu.hs"));
        // 2) ANDROID_ID 为空也要能给出稳定值（部分 ROM 的情况）
        eq("HASH_EMPTY_ID", "158d4cd5e8a05cff26e62207b4298760",
                DeviceIdentity.hash("", "io.heshu.hs"));
        eq("HASH_OTHER_ID", "b3d09feca3e36666243a643fca8c6e3c",
                DeviceIdentity.hash("abc123", "io.heshu.hs"));
        // 3) 稳定性与格式
        eq("HASH_STABLE", DeviceIdentity.hash("abc123", "io.heshu.hs"),
                DeviceIdentity.hash("abc123", "io.heshu.hs"));
        check("HASH_32HEX", DeviceIdentity.hash("abc123", "io.heshu.hs")
                .matches("[0-9a-f]{32}"));
        // 4) 包名参与混淆：同一 ANDROID_ID 在不同包名下结果不同
        check("HASH_PKG_SALT", !DeviceIdentity.hash("abc123", "io.heshu.hs")
                .equals(DeviceIdentity.hash("abc123", "io.heshu.hs2")));
        // 5) 输出不含原始 ANDROID_ID 明文
        check("HASH_NO_RAW", !DeviceIdentity.hash("9774d56d682e549c", "io.heshu.hs")
                .contains("9774"));
        // 6) null 安全
        eq("HASH_NULL", DeviceIdentity.hash(null, "io.heshu.hs"),
                DeviceIdentity.hash("", "io.heshu.hs"));

        System.out.println("===== DeviceIdentity " + checks + " checks passed =====");
    }

    private static void eq(String name, String expected, String actual) {
        checks++;
        if (!expected.equals(actual)) {
            throw new AssertionError(name + ": expected=" + expected + " actual=" + actual);
        }
    }

    private static void check(String name, boolean ok) {
        checks++;
        if (!ok) {
            throw new AssertionError(name + " failed");
        }
    }
}
