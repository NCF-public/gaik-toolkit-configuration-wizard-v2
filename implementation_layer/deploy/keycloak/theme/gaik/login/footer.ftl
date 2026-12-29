<#-- Under every sign-in page: the privacy notice, readable before anyone types an
     address or a password. No link while GAIK_PRIVACY_URL (keycloak.yaml) is unset. -->
<#macro content>
  <#if properties.gaikPrivacyUrl?has_content>
    <p class="gaik-privacy"><a href="${properties.gaikPrivacyUrl}" target="_blank" rel="noopener">${msg("gaikPrivacy")}</a></p>
  </#if>
</#macro>
