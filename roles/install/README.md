# install

 Install YunoHost on a fresh Debian 12 (Bookworm) or 13 (Trixie) system.
Converted from the official install script at https://install.yunohost.org/.
This role performs all steps up to (but not including) the post-installation.

## Table of contents

- [Requirements](#requirements)
- [Default Variables](#default-variables)
  - [yunohost_install_debian_codename](#yunohost_install_debian_codename)
  - [yunohost_install_distrib](#yunohost_install_distrib)
  - [yunohost_install_force](#yunohost_install_force)
  - [yunohost_install_gpg_key_url](#yunohost_install_gpg_key_url)
  - [yunohost_install_repo_url](#yunohost_install_repo_url)
  - [yunohost_install_upgrade_system](#yunohost_install_upgrade_system)
- [Dependencies](#dependencies)
- [License](#license)
- [Author](#author)

---

## Requirements

- Minimum Ansible version: `2.15`

## Default Variables

### yunohost_install_debian_codename

Debian codename of the target: bookworm (YunoHost 12) or trixie (YunoHost 13).
Detected from the target system, must match it.

**_Type:_** string<br />

#### Default value

```YAML
yunohost_install_debian_codename: "{{ ansible_facts['distribution_release'] }}"
```

### yunohost_install_distrib

YunoHost distribution channel (stable, testing, unstable).
YunoHost 13 on Debian 13 (Trixie) is only available in testing and unstable.
On Trixie, YunoHost manages the apt sources from the postinstall on and resets them
to the official repository with the stable and testing components.

**_Type:_** string<br />

#### Default value

```YAML
yunohost_install_distrib: stable
```

### yunohost_install_force

Skip pre-flight checks (docker detection, bind9/apache2 conflict).
Does not bypass the release and channel checks.

**_Type:_** boolean<br />

#### Default value

```YAML
yunohost_install_force: false
```

### yunohost_install_gpg_key_url

YunoHost GPG key URL (defaults to the one matching the Debian codename)

**_Type:_** string<br />

#### Default value

```YAML
yunohost_install_gpg_key_url: '{{ yunohost_install_repos[yunohost_install_debian_codename].gpg_key_url }}'
```

### yunohost_install_repo_url

YunoHost Debian repository base URL (defaults to the one matching the Debian codename)

**_Type:_** string<br />

#### Default value

```YAML
yunohost_install_repo_url: '{{ yunohost_install_repos[yunohost_install_debian_codename].repo_url }}'
```

### yunohost_install_upgrade_system

Perform a full dist-upgrade before installing YunoHost

**_Type:_** boolean<br />

#### Default value

```YAML
yunohost_install_upgrade_system: true
```

## Dependencies

None.

## License

GPL-2.0-or-later

## Author

plopoyop
